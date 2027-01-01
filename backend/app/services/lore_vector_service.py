"""Per-game chunks_fts & chunks_vec synchronization and coverage diagnostics."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

import sqlite_vec

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.knowledge_schema import (
    KnowledgeStats,
    ensure_vector_tables_sync,
    evaluate_vector_index_status,
    read_knowledge_stats_sync,
)
from app.db.sqlite_utils import utc_now_iso
from app.errors import AppError, ConflictError, NotFoundError
from app.schemas.assets import VectorSyncResponse
from app.schemas.documents import ChunkEmbeddingStatus
from app.schemas.games import IndexMismatchReason, IndexStatus
from app.schemas.settings import EmbeddingProtocol
from app.services.model_client import ModelClientService, ModelNotConfiguredError
from app.services.text_segmentation import (
    build_chunk_index_text,
    load_game_lexicon_terms_sync,
    segment_text_for_fts,
)

logger = logging.getLogger("gamelorehub.lore_vector_service")

CHUNK_EMBEDDING_BATCH_SIZE = 16


@dataclass(frozen=True, slots=True)
class ChunkVectorInput:
    """Composed embedding text and display metadata for a single lore chunk."""

    chunk_id: str
    document_id: str
    document_title: str
    seq_index: int
    heading_path: str
    text: str


@dataclass(frozen=True, slots=True)
class ChunkVectorCoverage:
    """Vector index status and chunk indexing coverage counts for a single game."""

    indexed_chunk_count: int
    total_chunk_count: int
    pending_chunk_count: int
    error_chunk_count: int
    index_status: IndexStatus
    mismatch_reason: IndexMismatchReason | None
    mismatch_message: str | None
    embedding_model: str | None
    embedding_protocol: EmbeddingProtocol | None
    embedding_dim: int | None
    global_embedding_dim: int | None
    global_embedding_model: str | None
    global_embedding_protocol: EmbeddingProtocol | None


def has_chunks_vec_table_sync(conn: sqlite3.Connection) -> bool:
    """Return True if the sqlite-vec chunks_vec virtual table exists in knowledge.db."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chunks_vec'"
    ).fetchone()
    return row is not None


def upsert_chunk_fts_sync(
    conn: sqlite3.Connection,
    *,
    chunk_id: str,
    heading_path: str,
    content: str,
    document_title: str = "",
    lexicon_terms: tuple[str, ...] | None = None,
) -> None:
    """Replace the FTS5 row for a single chunk using jieba + per-game entity lexicon."""
    conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (chunk_id,))
    terms = load_game_lexicon_terms_sync(conn) if lexicon_terms is None else lexicon_terms
    segmented = segment_text_for_fts(
        build_chunk_index_text(heading_path, content, document_title=document_title),
        extra_terms=terms,
    )
    if segmented:
        conn.execute(
            "INSERT INTO chunks_fts (chunk_id, segmented_text) VALUES (?, ?)",
            (chunk_id, segmented),
        )


def bulk_insert_chunks_fts_sync(
    conn: sqlite3.Connection,
    entries: list[tuple[str, str, str]] | list[tuple[str, str, str, str]],
    *,
    lexicon_terms: tuple[str, ...] | None = None,
) -> None:
    """Insert (chunk_id, heading_path, content[, document_title]) tuples into chunks_fts."""
    if not entries:
        return
    terms = load_game_lexicon_terms_sync(conn) if lexicon_terms is None else lexicon_terms
    rows_to_insert: list[tuple[str, str]] = []
    for entry in entries:
        chunk_id = entry[0]
        heading_path = entry[1]
        content = entry[2]
        doc_title = entry[3] if len(entry) >= 4 else ""
        segmented = segment_text_for_fts(
            build_chunk_index_text(heading_path, content, document_title=doc_title),
            extra_terms=terms,
        )
        if segmented:
            rows_to_insert.append((chunk_id, segmented))
    if rows_to_insert:
        conn.executemany(
            "INSERT INTO chunks_fts (chunk_id, segmented_text) VALUES (?, ?)",
            rows_to_insert,
        )


def rebuild_all_chunks_fts_sync(conn: sqlite3.Connection) -> int:
    """Rebuild the entire chunks_fts index with document titles and per-game entity lexicon."""
    conn.execute("DELETE FROM chunks_fts")
    lexicon_terms = load_game_lexicon_terms_sync(conn)
    rows = conn.execute(
        """
        SELECT c.id, c.heading_path, c.content, d.title AS document_title
        FROM chunks c
        INNER JOIN documents d ON d.id = c.document_id
        ORDER BY c.document_id ASC, c.seq_index ASC
        """
    ).fetchall()
    entries = [
        (
            str(r["id"]),
            str(r["heading_path"] or ""),
            str(r["content"] or ""),
            str(r["document_title"] or ""),
        )
        for r in rows
    ]
    bulk_insert_chunks_fts_sync(conn, entries, lexicon_terms=lexicon_terms)
    return len(entries)


def delete_chunk_fts_sync(conn: sqlite3.Connection, chunk_ids: list[str]) -> None:
    """Delete FTS5 entries for the specified chunk IDs."""
    unique_ids = list(dict.fromkeys(chunk_ids))
    if not unique_ids:
        return
    placeholders = ", ".join("?" for _ in unique_ids)
    conn.execute(
        f"DELETE FROM chunks_fts WHERE chunk_id IN ({placeholders})",
        unique_ids,
    )


def delete_chunk_vectors_sync(conn: sqlite3.Connection, chunk_ids: list[str]) -> None:
    """Remove vector rows for deleted or emptied chunks if chunks_vec exists."""
    unique_ids = list(dict.fromkeys(chunk_ids))
    if not unique_ids or not has_chunks_vec_table_sync(conn):
        return
    placeholders = ", ".join("?" for _ in unique_ids)
    conn.execute(
        f"DELETE FROM chunks_vec WHERE chunk_id IN ({placeholders})",
        unique_ids,
    )


def mark_chunks_embedding_status_sync(
    conn: sqlite3.Connection,
    chunk_ids: list[str],
    status: ChunkEmbeddingStatus,
) -> None:
    """Update embedding_status for existing chunks (without touching is_manual_edited)."""
    unique_ids = list(dict.fromkeys(chunk_ids))
    if not unique_ids:
        return
    placeholders = ", ".join("?" for _ in unique_ids)
    conn.execute(
        f"""
        UPDATE chunks
        SET embedding_status = ?, updated_at = ?
        WHERE id IN ({placeholders})
        """,
        [status, utc_now_iso(), *unique_ids],
    )


def upsert_chunk_vectors_sync(
    conn: sqlite3.Connection,
    *,
    vectors_by_chunk_id: dict[str, list[float]],
    delete_ids: list[str],
    embedding_dim: int,
    embedding_model: str | None,
    embedding_protocol: EmbeddingProtocol | None = None,
) -> int:
    """Upsert chunk vectors into chunks_vec with strict vector space validation & orphan guard."""
    if delete_ids:
        delete_chunk_vectors_sync(conn, delete_ids)

    if not vectors_by_chunk_id:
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

    candidate_ids = list(vectors_by_chunk_id.keys())
    placeholders = ", ".join("?" for _ in candidate_ids)
    existing_rows = conn.execute(
        f"SELECT id FROM chunks WHERE id IN ({placeholders})",
        candidate_ids,
    ).fetchall()
    existing_ids = {str(r["id"]) for r in existing_rows}

    now = utc_now_iso()
    written = 0
    written_ids: list[str] = []
    for chunk_id, vector in vectors_by_chunk_id.items():
        if chunk_id not in existing_ids:
            continue
        blob = sqlite_vec.serialize_float32(vector)
        conn.execute("DELETE FROM chunks_vec WHERE chunk_id = ?", (chunk_id,))
        conn.execute(
            "INSERT INTO chunks_vec (chunk_id, embedding) VALUES (?, ?)",
            (chunk_id, blob),
        )
        written_ids.append(chunk_id)
        written += 1

    if written_ids:
        w_placeholders = ", ".join("?" for _ in written_ids)
        conn.execute(
            f"""
            UPDATE chunks
            SET embedding_status = 'ready', updated_at = ?
            WHERE id IN ({w_placeholders})
            """,
            [now, *written_ids],
        )

    return written


def load_chunk_vector_inputs_sync(
    conn: sqlite3.Connection,
    *,
    chunk_ids: list[str] | None = None,
    document_id: str | None = None,
) -> list[ChunkVectorInput]:
    """Load chunks and compose their canonical indexable embedding texts."""
    if chunk_ids is not None:
        unique_ids = list(dict.fromkeys(chunk_ids))
        if not unique_ids:
            return []
        placeholders = ", ".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"""
            SELECT
                c.id, c.document_id, c.seq_index, c.heading_path, c.content,
                d.title AS document_title
            FROM chunks c
            INNER JOIN documents d ON d.id = c.document_id
            WHERE c.id IN ({placeholders})
            ORDER BY c.document_id ASC, c.seq_index ASC, c.id ASC
            """,
            unique_ids,
        ).fetchall()
    elif document_id is not None:
        rows = conn.execute(
            """
            SELECT
                c.id, c.document_id, c.seq_index, c.heading_path, c.content,
                d.title AS document_title
            FROM chunks c
            INNER JOIN documents d ON d.id = c.document_id
            WHERE c.document_id = ?
            ORDER BY c.seq_index ASC, c.id ASC
            """,
            (document_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT
                c.id, c.document_id, c.seq_index, c.heading_path, c.content,
                d.title AS document_title
            FROM chunks c
            INNER JOIN documents d ON d.id = c.document_id
            ORDER BY c.document_id ASC, c.seq_index ASC, c.id ASC
            """
        ).fetchall()

    inputs: list[ChunkVectorInput] = []
    for row in rows:
        heading_path = str(row["heading_path"] or "")
        content = str(row["content"] or "")
        doc_title = str(row["document_title"] or "")
        text = build_chunk_index_text(heading_path, content, document_title=doc_title)
        inputs.append(
            ChunkVectorInput(
                chunk_id=str(row["id"]),
                document_id=str(row["document_id"]),
                document_title=doc_title,
                seq_index=int(row["seq_index"]),
                heading_path=heading_path,
                text=text,
            )
        )
    return inputs


def read_chunk_vector_coverage_sync(
    conn: sqlite3.Connection,
    *,
    global_dim: int | None,
    global_model: str | None = None,
    global_protocol: EmbeddingProtocol | None = None,
) -> ChunkVectorCoverage:
    """Compute vector index readiness, consistency status, and chunk indexing coverage."""
    stats = read_knowledge_stats_sync(conn)
    evaluation = evaluate_vector_index_status(
        stats,
        global_dim=global_dim,
        global_model=global_model,
        global_protocol=global_protocol,
    )

    indexed_count = 0
    if has_chunks_vec_table_sync(conn):
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM chunks_vec v
            INNER JOIN chunks c ON c.id = v.chunk_id
            """
        ).fetchone()
        indexed_count = int(row["cnt"]) if row is not None else 0

    status_rows = conn.execute(
        """
        SELECT embedding_status, COUNT(*) AS cnt
        FROM chunks
        GROUP BY embedding_status
        """
    ).fetchall()
    counts = {str(r["embedding_status"]): int(r["cnt"]) for r in status_rows}
    pending_count = counts.get("pending", 0)
    error_count = counts.get("error", 0)

    return ChunkVectorCoverage(
        indexed_chunk_count=indexed_count,
        total_chunk_count=stats.chunk_count,
        pending_chunk_count=pending_count,
        error_chunk_count=error_count,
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


class LoreVectorService:
    """Handles incremental chunks_vec synchronization with explicit non-silent degradation."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        model_client: ModelClientService,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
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

    async def sync_chunks(
        self,
        game_id: str,
        chunk_ids: list[str],
        *,
        strict: bool = False,
    ) -> VectorSyncResponse:
        """Incrementally compute and upsert chunks_vec for the specified chunk IDs.

        When strict=False (used by doc_ingest graceful degradation and manual chunk edits),
        Embedding errors or dimension mismatches update chunks.embedding_status accordingly and
        return an explicit non-silent VectorSyncResponse instead of discarding saved text & FTS5.
        """
        unique_ids = list(dict.fromkeys(chunk_ids))
        if not unique_ids:
            return VectorSyncResponse(status="skipped", indexedCount=0, skippedCount=0)

        safe_id, _record, ctx = await self._resolve_game_context(game_id)

        try:
            return await self._sync_chunks_impl(ctx, unique_ids)
        except ModelNotConfiguredError as exc:
            await self._safe_mark_status(ctx, unique_ids, "pending")
            if strict:
                raise
            return VectorSyncResponse(
                status="unconfigured",
                code=exc.code,
                message=(
                    "切片正文与中文关键词索引已保存，但尚未配置 Embedding 模型，"
                    "暂未写入语义向量索引"
                ),
                indexedCount=0,
                skippedCount=len(unique_ids),
            )
        except ConflictError as exc:
            await self._safe_mark_status(ctx, unique_ids, "error")
            if strict:
                raise
            status_val = "dim_mismatch" if exc.code == "EMBEDDING_DIM_MISMATCH" else "error"
            return VectorSyncResponse(
                status=status_val,
                code=exc.code,
                message=f"切片正文与中文关键词索引已保存，但向量同步失败：{exc.message}",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )
        except AppError as exc:
            await self._safe_mark_status(ctx, unique_ids, "error")
            if strict:
                raise
            logger.warning("Chunk vector sync failed for game %s: %s", safe_id, exc.message)
            return VectorSyncResponse(
                status="error",
                code=exc.code,
                message=f"切片正文与中文关键词索引已保存，但向量重算失败：{exc.message}",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )
        except Exception as exc:
            await self._safe_mark_status(ctx, unique_ids, "error")
            if strict:
                raise
            logger.exception("Unexpected error syncing chunk vectors for game %s", safe_id)
            return VectorSyncResponse(
                status="error",
                code="VECTOR_SYNC_ERROR",
                message=f"切片正文与中文关键词索引已保存，但向量重算出现异常：{exc}",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )

    @staticmethod
    async def _safe_mark_status(
        ctx: GameContext,
        chunk_ids: list[str],
        status: ChunkEmbeddingStatus,
    ) -> None:
        if ctx.is_closed or not chunk_ids:
            return
        try:
            await ctx.run_write(
                lambda conn: mark_chunks_embedding_status_sync(conn, chunk_ids, status)
            )
        except Exception:
            pass

    async def _sync_chunks_impl(
        self,
        ctx: GameContext,
        unique_ids: list[str],
    ) -> VectorSyncResponse:
        def _load(conn: sqlite3.Connection) -> tuple[list[ChunkVectorInput], KnowledgeStats]:
            stats = read_knowledge_stats_sync(conn)
            inputs = load_chunk_vector_inputs_sync(conn, chunk_ids=unique_ids)
            return inputs, stats

        inputs, stats = await ctx.run_read(_load)
        game_dim = stats.embedding_dim
        tables_ready = stats.vector_tables_ready
        found_ids = {item.chunk_id for item in inputs}
        to_embed = [item for item in inputs if item.text]
        to_delete = [item.chunk_id for item in inputs if not item.text]
        to_delete.extend(cid for cid in unique_ids if cid not in found_ids)

        if not to_embed:
            if to_delete:
                await ctx.run_write(lambda conn: delete_chunk_vectors_sync(conn, to_delete))
            return VectorSyncResponse(
                status="skipped",
                message="切片暂无可向量化内容，已跳过向量写入",
                indexedCount=0,
                skippedCount=len(unique_ids),
            )

        # Fail fast on unconfigured Embedding or vector space mismatch before upstream calls.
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

        vectors_by_chunk_id: dict[str, list[float]] = {}
        failed_ids: list[str] = []
        first_item_error: AppError | None = None
        actual_dim: int | None = None
        actual_model: str = emb_cfg.model
        actual_protocol: EmbeddingProtocol = emb_cfg.protocol

        def _validate_dim(dim: int) -> None:
            nonlocal actual_dim
            if actual_dim is None:
                actual_dim = dim
            elif dim != actual_dim:
                raise ConflictError(
                    f"Embedding 响应维度发生漂移（{actual_dim} vs {dim}）",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={"reason": "dim", "expectedDim": actual_dim, "actualDim": dim},
                )
            if tables_ready and game_dim is not None and dim != game_dim:
                raise ConflictError(
                    f"当前游戏向量索引维度为 {game_dim}，但当前模型实测输出为 {dim} 维，"
                    f"请先点击「一键重建向量索引」",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={
                        "reason": "dim",
                        "gameDim": game_dim,
                        "globalDim": emb_cfg.dimensions,
                        "actualDim": dim,
                    },
                )
            if not tables_ready and emb_cfg.dimensions is not None and dim != emb_cfg.dimensions:
                raise ConflictError(
                    f"全局 Embedding 设定维度为 {emb_cfg.dimensions}，但模型实际返回 "
                    f"{dim} 维，请在「模型与系统设置」中核对并探测维度后重试",
                    code="EMBEDDING_DIM_MISMATCH",
                    details={
                        "reason": "dim",
                        "gameDim": None,
                        "globalDim": emb_cfg.dimensions,
                        "actualDim": dim,
                    },
                )

        batch_size = max(CHUNK_EMBEDDING_BATCH_SIZE, emb_cfg.concurrency)
        for start in range(0, len(to_embed), batch_size):
            batch = to_embed[start : start + batch_size]
            try:
                batch_res = await self._model_client.embed_texts(
                    [item.text for item in batch],
                    is_query=False,
                    task="lore",
                )
                _validate_dim(batch_res.dimension)
                actual_model = batch_res.model
                actual_protocol = batch_res.protocol
                for item, vector in zip(batch, batch_res.vectors, strict=True):
                    vectors_by_chunk_id[item.chunk_id] = vector
            except ConflictError:
                raise
            except AppError as batch_err:
                if len(batch) == 1:
                    failed_ids.append(batch[0].chunk_id)
                    if first_item_error is None:
                        first_item_error = batch_err
                    continue
                # Fallback per chunk so one bad item doesn't discard sibling embeddings.
                for item in batch:
                    try:
                        vec, meta = await self._model_client.embed_text(
                            item.text,
                            is_query=False,
                            task="lore",
                        )
                        _validate_dim(meta.dimension)
                        actual_model = meta.model
                        actual_protocol = meta.protocol
                        vectors_by_chunk_id[item.chunk_id] = vec
                    except ConflictError:
                        raise
                    except AppError as item_err:
                        failed_ids.append(item.chunk_id)
                        if first_item_error is None:
                            first_item_error = item_err

        written = 0
        if vectors_by_chunk_id and actual_dim is not None:
            written = await ctx.run_write(
                lambda conn: upsert_chunk_vectors_sync(
                    conn,
                    vectors_by_chunk_id=vectors_by_chunk_id,
                    delete_ids=to_delete,
                    embedding_dim=actual_dim,
                    embedding_model=actual_model,
                    embedding_protocol=actual_protocol,
                )
            )
        elif to_delete:
            await ctx.run_write(lambda conn: delete_chunk_vectors_sync(conn, to_delete))

        if failed_ids:
            await self._safe_mark_status(ctx, failed_ids, "error")
            err_msg = first_item_error.message if first_item_error else "部分切片向量化失败"
            err_code = first_item_error.code if first_item_error else "VECTOR_SYNC_ERROR"
            if written == 0 and first_item_error is not None:
                raise first_item_error
            return VectorSyncResponse(
                status="error",
                code=err_code,
                message=(
                    f"已同步 {written} 条切片向量，{len(failed_ids)} 条失败：{err_msg}"
                ),
                indexedCount=written,
                skippedCount=len(unique_ids) - written,
            )

        return VectorSyncResponse(
            status="synced",
            indexedCount=written,
            skippedCount=len(unique_ids) - written,
        )
