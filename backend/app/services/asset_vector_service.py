"""Per-game assets_vec vector indexing, dimension protection, and text-to-image semantic search."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import struct
from dataclasses import dataclass

import sqlite_vec

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy is installed in standard runtime
    np = None  # type: ignore[assignment]

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.knowledge_schema import (
    KnowledgeStats,
    ensure_vector_tables_sync,
    evaluate_vector_index_status,
    read_knowledge_stats_sync,
)
from app.errors import AppError, ConflictError, NotFoundError
from app.schemas.assets import (
    AssetEntityBindingResponse,
    AssetItemResponse,
    VectorSyncResponse,
)
from app.schemas.entities import EntitySummaryResponse
from app.schemas.games import IndexMismatchReason, IndexStatus
from app.schemas.search import (
    AssetSearchHitResponse,
    SearchMetaResponse,
    SearchRequest,
    SearchResponse,
)
from app.schemas.settings import EmbeddingProtocol
from app.services.image_processing import (
    encode_image_data_uri,
    get_or_create_multimodal_jpeg,
    multimodal_cache_filename,
)
from app.services.model_client import (
    ASSET_ROLE_ZH_LABELS,
    ENTITY_TYPE_ZH_LABELS,
    ModelClientService,
    ModelNotConfiguredError,
    MultimodalEmbeddingItem,
)
from app.services.reference_protocol import build_ref_uri
from app.services.settings_service import SettingsService

logger = logging.getLogger("gamelorehub.asset_vector_service")

EMBEDDING_BATCH_SIZE = 16
MAX_KNN_CANDIDATES = 4096
UNASSIGNED_ENTITY_FILTER = "unassigned"


@dataclass(frozen=True, slots=True)
class AssetEntityEmbeddingPart:
    """Entity binding data contributing to an asset's semantic embedding text."""

    entity_name: str
    entity_aliases: tuple[str, ...]
    entity_type: str
    asset_role: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class AssetVectorInput:
    """Composed embedding text and disk storage metadata for a single asset."""

    asset_id: str
    original_name: str
    storage_name: str
    text: str


@dataclass(frozen=True, slots=True)
class AssetVectorCoverage:
    """Vector index status and asset vector coverage counts for a single game."""

    indexed_asset_count: int
    indexable_asset_count: int
    index_status: IndexStatus
    mismatch_reason: IndexMismatchReason | None
    mismatch_message: str | None
    embedding_model: str | None
    embedding_protocol: EmbeddingProtocol | None
    embedding_dim: int | None
    global_embedding_dim: int | None
    global_embedding_model: str | None
    global_embedding_protocol: EmbeddingProtocol | None


async def build_asset_multimodal_embedding_item(
    ctx: GameContext,
    item: AssetVectorInput,
) -> MultimodalEmbeddingItem:
    """Load/cache an asset image as a <=1024px & <=1MP JPEG Data URI + metadata."""
    asset_path = ctx.resolve_subpath("assets", item.storage_name)
    cache_path = ctx.resolve_subpath("mmCache", multimodal_cache_filename(item.asset_id))
    jpeg_bytes = await asyncio.to_thread(
        get_or_create_multimodal_jpeg,
        asset_path,
        cache_path,
    )
    data_uri = encode_image_data_uri(jpeg_bytes, mime_type="image/jpeg")
    cleaned_text = item.text.strip() or None
    return MultimodalEmbeddingItem(text=cleaned_text, image_data_uris=(data_uri,))


def rank_filtered_vectors_exact_sync(
    conn: sqlite3.Connection,
    *,
    table_name: str,
    id_column: str,
    allowed_ids: list[str],
    query_vec: list[float],
    limit: int,
) -> list[tuple[str, float]]:
    """Compute exact cosine distances over an arbitrary-sized filtered ID subset (no k=4096 cap)."""
    if not allowed_ids or limit <= 0 or not query_vec:
        return []
    if table_name not in ("chunks_vec", "assets_vec") or id_column not in ("chunk_id", "asset_id"):
        raise ValueError(f"Unsupported vector table: {table_name}.{id_column}")

    dim = len(query_vec)
    expected_bytes = dim * 4
    unique_ids = list(dict.fromkeys(allowed_ids))

    ids_out: list[str] = []
    blobs_out: list[bytes] = []
    # Chunk SQL IN-clauses under SQLite's variable limit (999).
    for start in range(0, len(unique_ids), 800):
        batch = unique_ids[start : start + 800]
        placeholders = ", ".join("?" for _ in batch)
        rows = conn.execute(
            f"SELECT {id_column}, embedding FROM {table_name} "
            f"WHERE {id_column} IN ({placeholders})",
            batch,
        ).fetchall()
        for row in rows:
            blob = bytes(row["embedding"])
            if len(blob) != expected_bytes:
                continue
            ids_out.append(str(row[id_column]))
            blobs_out.append(blob)

    if not ids_out:
        return []

    if np is not None:
        q = np.asarray(query_vec, dtype=np.float32)
        q_norm = float(np.linalg.norm(q))
        if q_norm <= 0.0:
            return []
        q_unit = q / q_norm
        mat = np.frombuffer(b"".join(blobs_out), dtype=np.float32).reshape(len(ids_out), dim)
        norms = np.linalg.norm(mat, axis=1)
        valid_mask = norms > 0.0
        if not np.any(valid_mask):
            return []
        sims = np.full(len(ids_out), -1.0, dtype=np.float32)
        sims[valid_mask] = (mat[valid_mask] @ q_unit) / norms[valid_mask]
        distances = np.clip(1.0 - sims, 0.0, 2.0)
        k = min(limit, len(ids_out))
        if k < len(ids_out):
            top_idx = np.argpartition(distances, k - 1)[:k]
            top_idx = top_idx[np.argsort(distances[top_idx])]
        else:
            top_idx = np.argsort(distances)
        return [(ids_out[int(i)], float(distances[int(i)])) for i in top_idx]

    q_norm_py = math.sqrt(sum(x * x for x in query_vec))
    if q_norm_py <= 0.0:
        return []
    scored: list[tuple[str, float]] = []
    unpack_fmt = f"<{dim}f"
    for item_id, blob in zip(ids_out, blobs_out, strict=True):
        vec = struct.unpack(unpack_fmt, blob)
        v_norm = math.sqrt(sum(x * x for x in vec))
        if v_norm <= 0.0:
            continue
        sim = sum(a * b for a, b in zip(query_vec, vec, strict=True)) / (q_norm_py * v_norm)
        scored.append((item_id, max(0.0, min(2.0, 1.0 - sim))))
    scored.sort(key=lambda pair: pair[1])
    return scored[:limit]


async def prepare_asset_multimodal_embedding_items(
    ctx: GameContext,
    items: list[AssetVectorInput],
    *,
    concurrency: int = 8,
) -> list[MultimodalEmbeddingItem]:
    """Prepare a batch of asset multimodal embedding payloads concurrently off the event loop."""
    sem = asyncio.Semaphore(max(1, min(8, concurrency)))

    async def _prep(item: AssetVectorInput) -> MultimodalEmbeddingItem:
        async with sem:
            return await build_asset_multimodal_embedding_item(ctx, item)

    return list(await asyncio.gather(*(_prep(item) for item in items)))


def _parse_json_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if isinstance(item, str) and item.strip()]


def build_asset_embedding_text(
    *,
    vlm_caption: str,
    tags: list[str],
    bindings: list[AssetEntityEmbeddingPart],
) -> str:
    """Compose canonical embedding text from bound entities, roles, tags, and vlm_caption."""
    sections: list[str] = []

    if bindings:
        entity_entries: list[str] = []
        for binding in bindings:
            type_label = ENTITY_TYPE_ZH_LABELS.get(binding.entity_type, binding.entity_type)
            role_label = ASSET_ROLE_ZH_LABELS.get(binding.asset_role, binding.asset_role)
            qualifiers = [type_label, f"用途：{role_label}"]
            if binding.entity_aliases:
                qualifiers.append(f"别名：{'/'.join(binding.entity_aliases[:6])}")
            if binding.note.strip():
                qualifiers.append(f"备注：{binding.note.strip()}")
            entity_entries.append(f"{binding.entity_name}（{'；'.join(qualifiers)}）")
        sections.append(f"关联实体：{'；'.join(entity_entries)}")

    cleaned_tags = [tag.strip() for tag in tags if tag.strip()]
    if cleaned_tags:
        sections.append(f"标签：{'、'.join(cleaned_tags)}")

    cleaned_caption = vlm_caption.strip()
    if cleaned_caption:
        sections.append(f"画面描述：{cleaned_caption}")

    return "\n".join(sections).strip()


def has_assets_vec_table_sync(conn: sqlite3.Connection) -> bool:
    """Return True if the sqlite-vec assets_vec virtual table exists in knowledge.db."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'assets_vec'"
    ).fetchone()
    return row is not None


def delete_asset_vectors_sync(conn: sqlite3.Connection, asset_ids: list[str]) -> None:
    """Remove vector rows for deleted or emptied assets if assets_vec exists."""
    unique_ids = list(dict.fromkeys(asset_ids))
    if not unique_ids or not has_assets_vec_table_sync(conn):
        return
    placeholders = ", ".join("?" for _ in unique_ids)
    conn.execute(
        f"DELETE FROM assets_vec WHERE asset_id IN ({placeholders})",
        unique_ids,
    )


def upsert_asset_vectors_sync(
    conn: sqlite3.Connection,
    *,
    vectors_by_asset_id: dict[str, list[float]],
    delete_ids: list[str],
    embedding_dim: int,
    embedding_model: str | None,
    embedding_protocol: EmbeddingProtocol | None = None,
) -> int:
    """Upsert asset vectors into assets_vec with strict vector space validation & orphan guard."""
    if delete_ids:
        delete_asset_vectors_sync(conn, delete_ids)

    if not vectors_by_asset_id:
        return 0

    stats = read_knowledge_stats_sync(conn)
    if stats.vector_tables_ready and stats.embedding_dim is not None:
        evaluation = evaluate_vector_index_status(
            stats,
            global_dim=embedding_dim,
            global_model=embedding_model,
            global_protocol=embedding_protocol,
        )
        if evaluation.index_status == "dim_mismatch":
            raise ConflictError(
                evaluation.mismatch_message
                or (
                    f"当前游戏向量索引维度为 {stats.embedding_dim}，与当前 Embedding 返回维度 "
                    f"{embedding_dim} 不一致，请先点击「一键重建向量索引」"
                ),
                code="EMBEDDING_DIM_MISMATCH",
                details={
                    "reason": evaluation.mismatch_reason,
                    "gameDim": stats.embedding_dim,
                    "actualDim": embedding_dim,
                    "gameModel": stats.embedding_model,
                    "actualModel": embedding_model,
                    "gameProtocol": evaluation.effective_game_protocol,
                    "actualProtocol": embedding_protocol,
                },
            )
    else:
        ensure_vector_tables_sync(
            conn,
            embedding_dim=embedding_dim,
            embedding_model=embedding_model,
            embedding_protocol=embedding_protocol,
        )

    candidate_ids = list(vectors_by_asset_id.keys())
    placeholders = ", ".join("?" for _ in candidate_ids)
    existing_rows = conn.execute(
        f"SELECT id FROM assets WHERE id IN ({placeholders})",
        candidate_ids,
    ).fetchall()
    existing_ids = {str(r["id"]) for r in existing_rows}

    written = 0
    for asset_id, vector in vectors_by_asset_id.items():
        if asset_id not in existing_ids:
            continue
        blob = sqlite_vec.serialize_float32(vector)
        conn.execute("DELETE FROM assets_vec WHERE asset_id = ?", (asset_id,))
        conn.execute(
            "INSERT INTO assets_vec (asset_id, embedding) VALUES (?, ?)",
            (asset_id, blob),
        )
        written += 1

    return written


def load_asset_vector_inputs_sync(
    conn: sqlite3.Connection,
    asset_ids: list[str] | None = None,
) -> list[AssetVectorInput]:
    """Load assets and compose their indexable embedding texts."""
    if asset_ids is not None:
        unique_ids = list(dict.fromkeys(asset_ids))
        if not unique_ids:
            return []
        placeholders = ", ".join("?" for _ in unique_ids)
        asset_rows = conn.execute(
            f"""
            SELECT id, original_name, storage_name, tags_json, vlm_caption
            FROM assets
            WHERE id IN ({placeholders})
            ORDER BY created_at ASC, id ASC
            """,
            unique_ids,
        ).fetchall()
    else:
        asset_rows = conn.execute(
            """
            SELECT id, original_name, storage_name, tags_json, vlm_caption
            FROM assets
            ORDER BY created_at ASC, id ASC
            """
        ).fetchall()

    if not asset_rows:
        return []

    found_ids = [str(row["id"]) for row in asset_rows]
    placeholders = ", ".join("?" for _ in found_ids)
    binding_rows = conn.execute(
        f"""
        SELECT
            ae.asset_id, ae.asset_role, ae.note,
            e.name AS entity_name, e.aliases_json AS entity_aliases_json,
            e.type AS entity_type
        FROM asset_entities ae
        INNER JOIN entities e ON e.id = ae.entity_id
        WHERE ae.asset_id IN ({placeholders})
        ORDER BY ae.asset_id ASC, ae.sort_order ASC, ae.created_at ASC
        """,
        found_ids,
    ).fetchall()

    bindings_map: dict[str, list[AssetEntityEmbeddingPart]] = {aid: [] for aid in found_ids}
    for brow in binding_rows:
        aid = str(brow["asset_id"])
        bindings_map.setdefault(aid, []).append(
            AssetEntityEmbeddingPart(
                entity_name=str(brow["entity_name"]),
                entity_aliases=tuple(_parse_json_str_list(brow["entity_aliases_json"])),
                entity_type=str(brow["entity_type"]),
                asset_role=str(brow["asset_role"]),
                note=str(brow["note"]),
            )
        )

    inputs: list[AssetVectorInput] = []
    for row in asset_rows:
        aid = str(row["id"])
        text = build_asset_embedding_text(
            vlm_caption=str(row["vlm_caption"]),
            tags=_parse_json_str_list(row["tags_json"]),
            bindings=bindings_map.get(aid, []),
        )
        inputs.append(
            AssetVectorInput(
                asset_id=aid,
                original_name=str(row["original_name"]),
                storage_name=str(row["storage_name"]),
                text=text,
            )
        )
    return inputs


def read_asset_vector_coverage_sync(
    conn: sqlite3.Connection,
    *,
    global_dim: int | None,
    global_model: str | None = None,
    global_protocol: EmbeddingProtocol | None = None,
) -> AssetVectorCoverage:
    """Compute vector index readiness, consistency status, and asset indexing coverage."""
    stats = read_knowledge_stats_sync(conn)
    evaluation = evaluate_vector_index_status(
        stats,
        global_dim=global_dim,
        global_model=global_model,
        global_protocol=global_protocol,
    )

    indexed_count = 0
    if has_assets_vec_table_sync(conn):
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM assets_vec v
            INNER JOIN assets a ON a.id = v.asset_id
            """
        ).fetchone()
        indexed_count = int(row["cnt"]) if row is not None else 0

    is_multimodal_target = (
        global_protocol == "vllm_multimodal"
        or (global_protocol is None and evaluation.effective_game_protocol == "vllm_multimodal")
    )
    if is_multimodal_target:
        indexable_count = stats.asset_count
    else:
        idx_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM assets a
            WHERE TRIM(a.vlm_caption) != ''
               OR (TRIM(a.tags_json) != '' AND TRIM(a.tags_json) != '[]')
               OR EXISTS (
                   SELECT 1
                   FROM asset_entities ae
                   INNER JOIN entities e ON e.id = ae.entity_id
                   WHERE ae.asset_id = a.id
               )
            """
        ).fetchone()
        indexable_count = int(idx_row["cnt"]) if idx_row is not None else 0

    return AssetVectorCoverage(
        indexed_asset_count=indexed_count,
        indexable_asset_count=indexable_count,
        index_status=evaluation.index_status,
        mismatch_reason=evaluation.mismatch_reason,
        mismatch_message=evaluation.mismatch_message,
        embedding_model=stats.embedding_model,
        embedding_protocol=evaluation.effective_game_protocol,
        embedding_dim=stats.embedding_dim,
        global_embedding_dim=global_dim,
        global_embedding_model=(global_model.strip() or None) if global_model else None,
        global_embedding_protocol=(
            global_protocol if (global_model and global_model.strip()) else None
        ),
    )


class AssetVectorService:
    """Handles incremental assets_vec synchronization and text-to-image vector search."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        settings_service: SettingsService,
        model_client: ModelClientService,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._settings_service = settings_service
        self._model_client = model_client

    async def _resolve_game_context(self, game_id: str) -> tuple[str, GameRecord, GameContext]:
        safe_id = validate_game_id(game_id)
        record = await self._global_db.get_game(safe_id)
        if record is None:
            raise NotFoundError(
                f"未找到游戏项目：{safe_id}",
                code="GAME_NOT_FOUND",
                details={"gameId": safe_id},
            )
        ctx = await self._context_manager.get_context(safe_id)
        return safe_id, record, ctx

    async def sync_assets(
        self,
        game_id: str,
        asset_ids: list[str],
        *,
        strict: bool = False,
    ) -> VectorSyncResponse:
        """Incrementally recompute assets_vec for the specified assets.

        When strict=False (used for manual metadata/binding edits), Embedding errors or
        dimension mismatches are returned as explicit non-silent VectorSyncResponse alerts
        instead of rolling back saved user edits. When strict=True (used by VLM workers),
        errors are raised directly to the caller.
        """
        unique_ids = list(dict.fromkeys(asset_ids))
        if not unique_ids:
            return VectorSyncResponse(status="skipped", indexedCount=0, skippedCount=0)

        try:
            return await self._sync_assets_impl(game_id, unique_ids)
        except ModelNotConfiguredError as exc:
            if strict:
                raise
            return VectorSyncResponse(
                status="unconfigured",
                code=exc.code,
                message="元数据已保存，但尚未配置 Embedding 模型，暂未写入以文搜图向量索引",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )
        except ConflictError as exc:
            if strict:
                raise
            status_val = "dim_mismatch" if exc.code == "EMBEDDING_DIM_MISMATCH" else "error"
            return VectorSyncResponse(
                status=status_val,
                code=exc.code,
                message=f"元数据已保存，但向量同步失败：{exc.message}",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )
        except AppError as exc:
            if strict:
                raise
            logger.warning("Asset vector sync failed for game %s: %s", game_id, exc.message)
            return VectorSyncResponse(
                status="error",
                code=exc.code,
                message=f"元数据已保存，但向量重算失败：{exc.message}",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )
        except Exception as exc:
            if strict:
                raise
            logger.exception("Unexpected error syncing asset vectors for game %s", game_id)
            return VectorSyncResponse(
                status="error",
                code="VECTOR_SYNC_ERROR",
                message=f"元数据已保存，但向量重算出现异常：{exc}",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )

    async def _sync_assets_impl(
        self,
        game_id: str,
        unique_ids: list[str],
    ) -> VectorSyncResponse:
        _safe_id, _record, ctx = await self._resolve_game_context(game_id)

        def _load(conn: sqlite3.Connection) -> tuple[list[AssetVectorInput], KnowledgeStats]:
            stats = read_knowledge_stats_sync(conn)
            inputs = load_asset_vector_inputs_sync(conn, asset_ids=unique_ids)
            return inputs, stats

        inputs, stats = await ctx.run_read(_load)
        game_dim = stats.embedding_dim
        tables_ready = stats.vector_tables_ready
        found_ids = {item.asset_id for item in inputs}

        raw_models = await self._settings_service.get_raw_models_config()
        is_multimodal_cfg = raw_models.embedding.protocol == "vllm_multimodal"

        if is_multimodal_cfg:
            to_embed = [item for item in inputs if item.storage_name or item.text]
            to_delete = [
                item.asset_id for item in inputs if not item.storage_name and not item.text
            ]
        else:
            to_embed = [item for item in inputs if item.text]
            to_delete = [item.asset_id for item in inputs if not item.text]
        to_delete.extend(aid for aid in unique_ids if aid not in found_ids)

        # If nothing is indexable, only clean up any stale vectors without calling Embedding.
        if not to_embed:
            if to_delete:
                await ctx.run_write(lambda conn: delete_asset_vectors_sync(conn, to_delete))
            return VectorSyncResponse(
                status="skipped",
                message="当前素材暂无画面描述、标签或实体关联，已跳过向量写入",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )

        # Fail fast on unconfigured Embedding or vector space mismatch before HTTP calls.
        emb_cfg = await self._model_client.get_embedding_config()
        precheck = evaluate_vector_index_status(
            stats,
            global_dim=emb_cfg.dimensions,
            global_model=emb_cfg.model,
            global_protocol=emb_cfg.protocol,
        )
        if precheck.index_status == "dim_mismatch":
            raise ConflictError(
                precheck.mismatch_message
                or "当前游戏向量索引与全局 Embedding 配置不一致，请先点击「一键重建向量索引」",
                code="EMBEDDING_DIM_MISMATCH",
                details={
                    "reason": precheck.mismatch_reason,
                    "gameDim": game_dim,
                    "globalDim": emb_cfg.dimensions,
                    "gameModel": stats.embedding_model,
                    "globalModel": emb_cfg.model,
                    "gameProtocol": precheck.effective_game_protocol,
                    "globalProtocol": emb_cfg.protocol,
                },
            )

        vectors_by_asset_id: dict[str, list[float]] = {}
        failed_ids: list[str] = []
        first_item_error: AppError | None = None
        actual_dim: int | None = None
        actual_model: str = emb_cfg.model
        actual_protocol: EmbeddingProtocol = emb_cfg.protocol

        def _validate_dim(dim: int, model_name: str, protocol_name: EmbeddingProtocol) -> None:
            nonlocal actual_dim, actual_model, actual_protocol
            if actual_dim is None:
                actual_dim = dim
                actual_model = model_name
                actual_protocol = protocol_name
            elif dim != actual_dim:
                raise ConflictError(
                    f"Embedding 响应维度发生漂移（{actual_dim} vs {dim}）",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={"reason": "dim", "expectedDim": actual_dim, "actualDim": dim},
                )

            if tables_ready and game_dim is not None and actual_dim != game_dim:
                raise ConflictError(
                    f"当前游戏向量索引维度为 {game_dim}，但当前模型实测输出为 {actual_dim} 维，"
                    f"请先点击「一键重建向量索引」",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={
                        "reason": "dim",
                        "gameDim": game_dim,
                        "globalDim": emb_cfg.dimensions,
                        "actualDim": actual_dim,
                    },
                )
            if (
                not tables_ready
                and emb_cfg.dimensions is not None
                and actual_dim != emb_cfg.dimensions
            ):
                raise ConflictError(
                    f"全局 Embedding 设定维度为 {emb_cfg.dimensions}，但模型实际返回 "
                    f"{actual_dim} 维，请在「模型与系统设置」中核对并探测维度后重试",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={
                        "reason": "dim",
                        "gameDim": None,
                        "globalDim": emb_cfg.dimensions,
                        "actualDim": actual_dim,
                    },
                )

        batch_size = max(EMBEDDING_BATCH_SIZE, emb_cfg.concurrency)
        for start in range(0, len(to_embed), batch_size):
            batch = to_embed[start : start + batch_size]
            if emb_cfg.protocol == "vllm_multimodal":
                try:
                    mm_items = await prepare_asset_multimodal_embedding_items(
                        ctx,
                        batch,
                        concurrency=emb_cfg.concurrency,
                    )
                    batch_res = await self._model_client.embed_items(
                        mm_items,
                        is_query=False,
                        task="assets",
                    )
                    _validate_dim(batch_res.dimension, batch_res.model, batch_res.protocol)
                    for item, vector in zip(batch, batch_res.vectors, strict=True):
                        vectors_by_asset_id[item.asset_id] = vector
                except ConflictError:
                    raise
                except AppError as batch_err:
                    if len(batch) == 1:
                        failed_ids.append(batch[0].asset_id)
                        if first_item_error is None:
                            first_item_error = batch_err
                        continue
                    for item in batch:
                        try:
                            mm_item = await build_asset_multimodal_embedding_item(ctx, item)
                            vec, meta = await self._model_client.embed_multimodal_item(
                                mm_item,
                                is_query=False,
                                task="assets",
                            )
                            _validate_dim(meta.dimension, meta.model, meta.protocol)
                            vectors_by_asset_id[item.asset_id] = vec
                        except ConflictError:
                            raise
                        except AppError as item_err:
                            failed_ids.append(item.asset_id)
                            if first_item_error is None:
                                first_item_error = item_err
            else:
                batch_res = await self._model_client.embed_texts(
                    [item.text for item in batch],
                    is_query=False,
                    task="assets",
                )
                _validate_dim(batch_res.dimension, batch_res.model, batch_res.protocol)
                for item, vector in zip(batch, batch_res.vectors, strict=True):
                    vectors_by_asset_id[item.asset_id] = vector

        written = 0
        if vectors_by_asset_id and actual_dim is not None:
            written = await ctx.run_write(
                lambda conn: upsert_asset_vectors_sync(
                    conn,
                    vectors_by_asset_id=vectors_by_asset_id,
                    delete_ids=to_delete,
                    embedding_dim=actual_dim,
                    embedding_model=actual_model,
                    embedding_protocol=actual_protocol,
                )
            )
        elif to_delete:
            await ctx.run_write(lambda conn: delete_asset_vectors_sync(conn, to_delete))

        if failed_ids:
            err_msg = first_item_error.message if first_item_error else "部分素材多模态向量化失败"
            err_code = first_item_error.code if first_item_error else "VECTOR_SYNC_ERROR"
            if written == 0 and first_item_error is not None:
                raise first_item_error
            return VectorSyncResponse(
                status="error",
                code=err_code,
                message=f"已同步 {written} 张素材向量，{len(failed_ids)} 张失败：{err_msg}",
                indexedCount=written,
                skippedCount=len(unique_ids) - written,
            )

        return VectorSyncResponse(
            status="synced",
            indexedCount=written,
            skippedCount=len(unique_ids) - written,
        )

    async def search(
        self,
        game_id: str,
        request: SearchRequest,
        *,
        preloaded_coverage: AssetVectorCoverage | None = None,
        preloaded_total_assets: int | None = None,
    ) -> SearchResponse:
        """Execute unified per-game search (implementing mode='assets' semantic search)."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        raw_models = await self._settings_service.get_raw_models_config()
        global_dim = raw_models.embedding.dimensions
        global_model = raw_models.embedding.model.strip() or None
        global_protocol = raw_models.embedding.protocol if global_model else None

        if preloaded_coverage is not None and preloaded_total_assets is not None:
            coverage = preloaded_coverage
            total_assets = preloaded_total_assets
        else:
            def _read_index_state(conn: sqlite3.Connection) -> tuple[AssetVectorCoverage, int]:
                cov = read_asset_vector_coverage_sync(
                    conn,
                    global_dim=global_dim,
                    global_model=global_model,
                    global_protocol=global_protocol,
                )
                total_cnt = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
                return cov, total_cnt

            coverage, total_assets = await ctx.run_read(_read_index_state)

        # Modes reserved for P2 (lore) / P3 (entities) gracefully return empty lists for now.
        if request.mode in ("lore", "entities"):
            return SearchResponse(
                query=request.query,
                mode=request.mode,
                lore=[],
                entities=[],
                assets=[],
                meta=SearchMetaResponse(
                    usedRerank=False,
                    embeddingMismatch=(coverage.index_status == "dim_mismatch"),
                    indexStatus=coverage.index_status,
                    embeddingModel=coverage.embedding_model,
                    embeddingDim=coverage.embedding_dim,
                    globalEmbeddingDim=global_dim,
                    indexedAssetCount=coverage.indexed_asset_count,
                    totalAssetCount=total_assets,
                    warning="剧情切片与实体混合检索将在 P2/P3 阶段接入",
                ),
            )

        # Check vector space mismatch & Embedding configuration before querying assets_vec.
        if coverage.index_status == "dim_mismatch":
            raise ConflictError(
                coverage.mismatch_message
                or (
                    f"当前游戏向量索引维度（{coverage.embedding_dim}）与全局 Embedding 配置维度"
                    f"（{global_dim}）不一致，请先点击「一键重建向量索引」"
                ),
                code="EMBEDDING_DIM_MISMATCH",
                details={
                    "reason": coverage.mismatch_reason,
                    "gameDim": coverage.embedding_dim,
                    "globalDim": global_dim,
                    "gameModel": coverage.embedding_model,
                    "globalModel": global_model,
                    "gameProtocol": coverage.embedding_protocol,
                    "globalProtocol": global_protocol,
                },
            )

        await self._model_client.get_embedding_config()

        if coverage.indexed_asset_count == 0:
            warning_msg = (
                "当前游戏尚无视觉素材，请先上传素材并完成语义打标"
                if total_assets == 0
                else (
                    "当前游戏尚无已向量化的视觉素材，"
                    "请先重建视觉向量索引，或执行 VLM 打标/补充描述标签"
                )
            )
            return SearchResponse(
                query=request.query,
                mode=request.mode,
                lore=[],
                entities=[],
                assets=[],
                meta=SearchMetaResponse(
                    usedRerank=False,
                    embeddingMismatch=False,
                    indexStatus=coverage.index_status,
                    embeddingModel=coverage.embedding_model,
                    embeddingDim=coverage.embedding_dim,
                    globalEmbeddingDim=global_dim,
                    indexedAssetCount=0,
                    totalAssetCount=total_assets,
                    warning=warning_msg,
                ),
            )

        query_vec, emb_meta = await self._model_client.embed_text(
            request.query,
            is_query=True,
            task="assets",
        )
        if coverage.embedding_dim is not None and emb_meta.dimension != coverage.embedding_dim:
            raise ConflictError(
                f"当前游戏向量索引维度为 {coverage.embedding_dim}，但当前 Embedding 模型输出为 "
                f"{emb_meta.dimension} 维，请先点击「一键重建向量索引」",
                code="EMBEDDING_DIM_MISMATCH",
                details={
                    "reason": "dim",
                    "gameDim": coverage.embedding_dim,
                    "globalDim": global_dim,
                    "actualDim": emb_meta.dimension,
                },
            )

        has_filters = any(
            [
                request.entityId is not None,
                request.assetRole is not None,
                bool(request.tags),
                request.vlmStatus is not None,
            ]
        )
        knn_limit = (
            min(coverage.indexed_asset_count, MAX_KNN_CANDIDATES)
            if has_filters
            else min(coverage.indexed_asset_count, request.topK)
        )
        query_blob = sqlite_vec.serialize_float32(query_vec)
        required_tags_lower = {t.casefold() for t in request.tags}

        def _knn_and_filter(conn: sqlite3.Connection) -> list[AssetSearchHitResponse]:
            if has_filters:
                # Pre-filter matching assets in SQLite, then run exact cosine ranking over the
                # filtered subset so large galleries never truncate at k=4096.
                clauses: list[str] = []
                params: list[object] = []
                if request.vlmStatus is not None:
                    clauses.append("vlm_status = ?")
                    params.append(request.vlmStatus)
                where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                all_rows = conn.execute(
                    f"""
                    SELECT
                        id, original_name, storage_name, thumb_name, mime_type,
                        file_size, width, height, sha256, tags_json,
                        vlm_caption, vlm_caption_source, vlm_status, vlm_error,
                        created_at, updated_at
                    FROM assets
                    {where_sql}
                    """,
                    params,
                ).fetchall()
                if not all_rows:
                    return []

                candidate_rows_map: dict[str, sqlite3.Row] = {}
                for row in all_rows:
                    if required_tags_lower:
                        row_tags = _parse_json_str_list(row["tags_json"])
                        if not required_tags_lower.issubset({t.casefold() for t in row_tags}):
                            continue
                    candidate_rows_map[str(row["id"])] = row
                if not candidate_rows_map:
                    return []

                prelim_ids = list(candidate_rows_map.keys())
                bindings_map = self._load_bindings_map_sync(
                    conn,
                    game_id=safe_game_id,
                    asset_ids=prelim_ids,
                )
                allowed_ids = [
                    aid
                    for aid in prelim_ids
                    if self._matches_entity_role_filters(
                        bindings_map.get(aid, []),
                        entity_id=request.entityId,
                        asset_role=request.assetRole,
                    )
                ]
                if not allowed_ids:
                    return []

                ordered_distances = rank_filtered_vectors_exact_sync(
                    conn,
                    table_name="assets_vec",
                    id_column="asset_id",
                    allowed_ids=allowed_ids,
                    query_vec=query_vec,
                    limit=request.topK,
                )
                if not ordered_distances:
                    return []

                present_ids = [aid for aid, _ in ordered_distances]
                rows_by_id = candidate_rows_map
                cover_map = self._load_cover_map_sync(conn, present_ids)
            else:
                vec_rows = conn.execute(
                    """
                    SELECT asset_id, distance
                    FROM assets_vec
                    WHERE embedding MATCH ? AND k = ?
                    ORDER BY distance ASC
                    """,
                    (query_blob, knn_limit),
                ).fetchall()
                if not vec_rows:
                    return []

                ordered_distances = [
                    (str(r["asset_id"]), float(r["distance"])) for r in vec_rows
                ]
                candidate_ids = [aid for aid, _ in ordered_distances]
                placeholders = ", ".join("?" for _ in candidate_ids)
                asset_rows = conn.execute(
                    f"""
                    SELECT
                        id, original_name, storage_name, thumb_name, mime_type,
                        file_size, width, height, sha256, tags_json,
                        vlm_caption, vlm_caption_source, vlm_status, vlm_error,
                        created_at, updated_at
                    FROM assets
                    WHERE id IN ({placeholders})
                    """,
                    candidate_ids,
                ).fetchall()
                rows_by_id = {str(r["id"]): r for r in asset_rows}
                present_ids = [aid for aid in candidate_ids if aid in rows_by_id]
                if not present_ids:
                    return []

                bindings_map = self._load_bindings_map_sync(
                    conn,
                    game_id=safe_game_id,
                    asset_ids=present_ids,
                )
                cover_map = self._load_cover_map_sync(conn, present_ids)

            hits: list[AssetSearchHitResponse] = []
            for aid, distance in ordered_distances:
                row = rows_by_id.get(aid)
                if row is None:
                    continue
                if request.vlmStatus is not None and row["vlm_status"] != request.vlmStatus:
                    continue

                tags = _parse_json_str_list(row["tags_json"])
                if required_tags_lower:
                    asset_tag_keys = {t.casefold() for t in tags}
                    if not required_tags_lower.issubset(asset_tag_keys):
                        continue

                row_bindings = bindings_map.get(aid, [])
                if not self._matches_entity_role_filters(
                    row_bindings,
                    entity_id=request.entityId,
                    asset_role=request.assetRole,
                ):
                    continue

                score = round(max(0.0, min(1.0, 1.0 - distance)), 4)
                item = AssetItemResponse(
                    id=aid,
                    originalName=str(row["original_name"]),
                    storageName=str(row["storage_name"]),
                    thumbName=str(row["thumb_name"]),
                    mimeType=str(row["mime_type"]),
                    fileSize=int(row["file_size"]),
                    width=int(row["width"]),
                    height=int(row["height"]),
                    sha256=str(row["sha256"]),
                    tags=tags,
                    vlmCaption=str(row["vlm_caption"]),
                    vlmCaptionSource=row["vlm_caption_source"],
                    vlmStatus=row["vlm_status"],
                    vlmError=row["vlm_error"],
                    thumbUrl=f"/api/v1/games/{safe_game_id}/assets/{aid}/thumb",
                    fileUrl=f"/api/v1/games/{safe_game_id}/assets/{aid}/file",
                    refUri=build_ref_uri("asset", aid),
                    isGameCover=(game_record.cover_asset_id == aid),
                    coverEntityIds=cover_map.get(aid, []),
                    entities=row_bindings,
                    createdAt=str(row["created_at"]),
                    updatedAt=str(row["updated_at"]),
                )
                hits.append(
                    AssetSearchHitResponse(
                        asset=item,
                        score=score,
                        distance=round(distance, 6),
                    )
                )
                if len(hits) >= request.topK:
                    break

            return hits

        hits = await ctx.run_read(_knn_and_filter)
        return SearchResponse(
            query=request.query,
            mode=request.mode,
            lore=[],
            entities=[],
            assets=hits,
            meta=SearchMetaResponse(
                usedRerank=False,
                embeddingMismatch=False,
                indexStatus=coverage.index_status,
                embeddingModel=coverage.embedding_model or emb_meta.model,
                embeddingDim=coverage.embedding_dim or emb_meta.dimension,
                globalEmbeddingDim=global_dim,
                indexedAssetCount=coverage.indexed_asset_count,
                totalAssetCount=total_assets,
                warning=None,
            ),
        )

    @staticmethod
    def _matches_entity_role_filters(
        bindings: list[AssetEntityBindingResponse],
        *,
        entity_id: str | None,
        asset_role: str | None,
    ) -> bool:
        if entity_id == UNASSIGNED_ENTITY_FILTER:
            if bindings:
                return False
            return asset_role is None

        if entity_id is not None and asset_role is not None:
            return any(
                b.entityId == entity_id and b.assetRole == asset_role for b in bindings
            )
        if entity_id is not None:
            return any(b.entityId == entity_id for b in bindings)
        if asset_role is not None:
            return any(b.assetRole == asset_role for b in bindings)
        return True

    @staticmethod
    def _load_bindings_map_sync(
        conn: sqlite3.Connection,
        *,
        game_id: str,
        asset_ids: list[str],
    ) -> dict[str, list[AssetEntityBindingResponse]]:
        placeholders = ", ".join("?" for _ in asset_ids)
        rows = conn.execute(
            f"""
            SELECT
                ae.asset_id, ae.entity_id, ae.asset_role, ae.note,
                ae.sort_order, ae.created_at,
                e.type AS entity_type, e.name AS entity_name,
                e.faction AS entity_faction, e.cover_asset_id AS entity_cover_asset_id
            FROM asset_entities ae
            INNER JOIN entities e ON e.id = ae.entity_id
            WHERE ae.asset_id IN ({placeholders})
            ORDER BY ae.asset_id ASC, ae.sort_order ASC, ae.created_at ASC
            """,
            asset_ids,
        ).fetchall()

        result: dict[str, list[AssetEntityBindingResponse]] = {aid: [] for aid in asset_ids}
        for row in rows:
            aid = str(row["asset_id"])
            eid = str(row["entity_id"])
            explicit_cover = row["entity_cover_asset_id"]
            summary = EntitySummaryResponse(
                id=eid,
                type=row["entity_type"],
                name=str(row["entity_name"]),
                faction=str(row["entity_faction"]),
                coverAssetId=explicit_cover,
                coverThumbUrl=(
                    f"/api/v1/games/{game_id}/assets/{explicit_cover}/thumb"
                    if explicit_cover
                    else None
                ),
            )
            result.setdefault(aid, []).append(
                AssetEntityBindingResponse(
                    entityId=eid,
                    assetRole=row["asset_role"],
                    note=str(row["note"]),
                    sortOrder=int(row["sort_order"]),
                    createdAt=str(row["created_at"]),
                    isEntityCover=(explicit_cover == aid),
                    entity=summary,
                )
            )
        return result

    @staticmethod
    def _load_cover_map_sync(
        conn: sqlite3.Connection,
        asset_ids: list[str],
    ) -> dict[str, list[str]]:
        placeholders = ", ".join("?" for _ in asset_ids)
        rows = conn.execute(
            f"""
            SELECT id, cover_asset_id
            FROM entities
            WHERE cover_asset_id IN ({placeholders})
            ORDER BY name COLLATE NOCASE ASC
            """,
            asset_ids,
        ).fetchall()
        result: dict[str, list[str]] = {}
        for row in rows:
            aid = str(row["cover_asset_id"])
            result.setdefault(aid, []).append(str(row["id"]))
        return result
