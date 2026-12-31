"""Per-game assets_vec vector indexing, dimension protection, and text-to-image semantic search."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass

import sqlite_vec

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.knowledge_schema import (
    ensure_vector_tables_sync,
    read_knowledge_stats_sync,
)
from app.errors import AppError, ConflictError, NotFoundError
from app.schemas.assets import (
    AssetEntityBindingResponse,
    AssetItemResponse,
    VectorSyncResponse,
)
from app.schemas.entities import EntitySummaryResponse
from app.schemas.games import IndexStatus
from app.schemas.search import (
    AssetSearchHitResponse,
    SearchMetaResponse,
    SearchRequest,
    SearchResponse,
)
from app.services.model_client import (
    ASSET_ROLE_ZH_LABELS,
    ENTITY_TYPE_ZH_LABELS,
    ModelClientService,
    ModelNotConfiguredError,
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
    """Composed embedding text and metadata for a single asset."""

    asset_id: str
    original_name: str
    text: str


@dataclass(frozen=True, slots=True)
class AssetVectorCoverage:
    """Vector index status and asset vector coverage counts for a single game."""

    indexed_asset_count: int
    indexable_asset_count: int
    index_status: IndexStatus
    embedding_model: str | None
    embedding_dim: int | None
    global_embedding_dim: int | None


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
) -> int:
    """Upsert asset vectors into assets_vec with strict dimension validation and orphan guard."""
    if delete_ids:
        delete_asset_vectors_sync(conn, delete_ids)

    if not vectors_by_asset_id:
        return 0

    stats = read_knowledge_stats_sync(conn)
    if stats.vector_tables_ready and stats.embedding_dim is not None:
        if stats.embedding_dim != embedding_dim:
            raise ConflictError(
                f"当前游戏向量索引维度为 {stats.embedding_dim}，与当前 Embedding 返回维度 "
                f"{embedding_dim} 不一致，请先点击「重建视觉向量索引」",
                code="EMBEDDING_DIM_MISMATCH",
                details={
                    "gameDim": stats.embedding_dim,
                    "actualDim": embedding_dim,
                },
            )
    else:
        ensure_vector_tables_sync(
            conn,
            embedding_dim=embedding_dim,
            embedding_model=embedding_model,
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
            SELECT id, original_name, tags_json, vlm_caption
            FROM assets
            WHERE id IN ({placeholders})
            ORDER BY created_at ASC, id ASC
            """,
            unique_ids,
        ).fetchall()
    else:
        asset_rows = conn.execute(
            """
            SELECT id, original_name, tags_json, vlm_caption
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
                text=text,
            )
        )
    return inputs


def read_asset_vector_coverage_sync(
    conn: sqlite3.Connection,
    *,
    global_dim: int | None,
) -> AssetVectorCoverage:
    """Compute vector index readiness, dim status, and asset indexing coverage."""
    stats = read_knowledge_stats_sync(conn)

    if stats.embedding_dim is None or not stats.vector_tables_ready:
        index_status: IndexStatus = "uninitialized"
    elif global_dim is not None and stats.embedding_dim != global_dim:
        index_status = "dim_mismatch"
    else:
        index_status = "ready"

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

    all_inputs = load_asset_vector_inputs_sync(conn, asset_ids=None)
    indexable_count = sum(1 for item in all_inputs if item.text)

    return AssetVectorCoverage(
        indexed_asset_count=indexed_count,
        indexable_asset_count=indexable_count,
        index_status=index_status,
        embedding_model=stats.embedding_model,
        embedding_dim=stats.embedding_dim,
        global_embedding_dim=global_dim,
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

        def _load(conn: sqlite3.Connection) -> tuple[list[AssetVectorInput], int | None, bool]:
            stats = read_knowledge_stats_sync(conn)
            inputs = load_asset_vector_inputs_sync(conn, asset_ids=unique_ids)
            return inputs, stats.embedding_dim, stats.vector_tables_ready

        inputs, game_dim, tables_ready = await ctx.run_read(_load)
        found_ids = {item.asset_id for item in inputs}
        to_embed = [item for item in inputs if item.text]
        to_delete = [item.asset_id for item in inputs if not item.text]
        to_delete.extend(aid for aid in unique_ids if aid not in found_ids)

        # If nothing has indexable text, only clean up any stale vectors without calling Embedding.
        if not to_embed:
            if to_delete:
                await ctx.run_write(lambda conn: delete_asset_vectors_sync(conn, to_delete))
            return VectorSyncResponse(
                status="skipped",
                message="当前素材暂无画面描述、标签或实体关联，已跳过向量写入",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )

        # Fail fast on unconfigured Embedding or pre-known dimension mismatch before HTTP calls.
        emb_cfg = await self._model_client.get_embedding_config()
        if tables_ready and game_dim is not None and emb_cfg.dimensions is not None:
            if emb_cfg.dimensions != game_dim:
                raise ConflictError(
                    f"当前游戏向量索引维度（{game_dim}）与全局 Embedding 配置维度"
                    f"（{emb_cfg.dimensions}）不一致，请先点击「重建视觉向量索引」",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={
                        "gameDim": game_dim,
                        "globalDim": emb_cfg.dimensions,
                    },
                )

        vectors_by_asset_id: dict[str, list[float]] = {}
        actual_dim: int | None = None
        actual_model: str = emb_cfg.model

        for start in range(0, len(to_embed), EMBEDDING_BATCH_SIZE):
            batch = to_embed[start : start + EMBEDDING_BATCH_SIZE]
            batch_res = await self._model_client.embed_texts([item.text for item in batch])
            if actual_dim is None:
                actual_dim = batch_res.dimension
                actual_model = batch_res.model
            elif batch_res.dimension != actual_dim:
                raise ConflictError(
                    f"Embedding 响应维度发生漂移（{actual_dim} vs {batch_res.dimension}）",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={"expectedDim": actual_dim, "actualDim": batch_res.dimension},
                )

            if tables_ready and game_dim is not None and actual_dim != game_dim:
                raise ConflictError(
                    f"当前游戏向量索引维度为 {game_dim}，但当前模型实测输出为 {actual_dim} 维，"
                    f"请先点击「重建视觉向量索引」",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={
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
                        "gameDim": None,
                        "globalDim": emb_cfg.dimensions,
                        "actualDim": actual_dim,
                    },
                )

            for item, vector in zip(batch, batch_res.vectors, strict=True):
                vectors_by_asset_id[item.asset_id] = vector

        assert actual_dim is not None
        written = await ctx.run_write(
            lambda conn: upsert_asset_vectors_sync(
                conn,
                vectors_by_asset_id=vectors_by_asset_id,
                delete_ids=to_delete,
                embedding_dim=actual_dim,
                embedding_model=actual_model,
            )
        )
        return VectorSyncResponse(
            status="synced",
            indexedCount=written,
            skippedCount=len(unique_ids) - written,
        )

    async def search(self, game_id: str, request: SearchRequest) -> SearchResponse:
        """Execute unified per-game search (implementing mode='assets' semantic search)."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        raw_models = await self._settings_service.get_raw_models_config()
        global_dim = raw_models.embedding.dimensions

        def _read_index_state(conn: sqlite3.Connection) -> tuple[AssetVectorCoverage, int]:
            cov = read_asset_vector_coverage_sync(conn, global_dim=global_dim)
            total_assets = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
            return cov, total_assets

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

        # Check dimension mismatch & Embedding configuration before querying assets_vec.
        if coverage.index_status == "dim_mismatch":
            raise ConflictError(
                f"当前游戏向量索引维度（{coverage.embedding_dim}）与全局 Embedding 配置维度"
                f"（{global_dim}）不一致，请先点击「重建视觉向量索引」",
                code="EMBEDDING_DIM_MISMATCH",
                details={
                    "gameDim": coverage.embedding_dim,
                    "globalDim": global_dim,
                },
            )

        await self._model_client.get_embedding_config()

        if coverage.indexed_asset_count == 0:
            warning_msg = (
                "当前游戏尚无视觉素材，请先上传素材并完成语义打标"
                if total_assets == 0
                else (
                    "当前游戏尚无已向量化的视觉素材，"
                    "请先执行 VLM 打标、补充描述/标签或重建视觉向量索引"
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

        query_vec, emb_meta = await self._model_client.embed_text(request.query)
        if coverage.embedding_dim is not None and emb_meta.dimension != coverage.embedding_dim:
            raise ConflictError(
                f"当前游戏向量索引维度为 {coverage.embedding_dim}，但当前 Embedding 模型输出为 "
                f"{emb_meta.dimension} 维，请先点击「重建视觉向量索引」",
                code="EMBEDDING_DIM_MISMATCH",
                details={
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

            ordered_distances: list[tuple[str, float]] = [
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
