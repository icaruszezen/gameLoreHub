"""Per-game asynchronous job queue, concurrency-bounded VLM worker, and vector reindex worker."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.knowledge_schema import recreate_vector_tables_sync
from app.db.sqlite_utils import utc_now_iso
from app.errors import AppError, BadRequestError, ConflictError, NotFoundError
from app.schemas.assets import MAX_TAGS_COUNT, normalize_tags
from app.schemas.entities import UUID_LOWER_RE
from app.schemas.jobs import (
    JobItemErrorResponse,
    JobListResponse,
    JobResponse,
    JobStatus,
    JobType,
    ReindexResponse,
    VlmBatchRequest,
    VlmBatchResponse,
)
from app.schemas.settings import EmbeddingProtocol
from app.services.asset_vector_service import (
    EMBEDDING_BATCH_SIZE,
    AssetVectorInput,
    AssetVectorService,
    build_asset_multimodal_embedding_item,
    load_asset_vector_inputs_sync,
    prepare_asset_multimodal_embedding_items,
    upsert_asset_vectors_sync,
)
from app.services.chunking import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_MIN_CHUNK_SIZE,
    ChunkDraft,
    chunk_sections,
)
from app.services.document_parser import (
    DocumentFormat,
    DocumentParseError,
    JsonFieldMapping,
    ParsedDocument,
    extracted_cache_filename,
    parse_document_file,
)
from app.services.folder_utils import normalize_folder_path
from app.services.image_processing import prepare_image_for_vlm, write_bytes_atomic
from app.services.lore_vector_service import (
    ChunkVectorInput,
    LoreVectorService,
    bulk_insert_chunks_fts_sync,
    delete_chunk_fts_sync,
    delete_chunk_vectors_sync,
    load_chunk_vector_inputs_sync,
    mark_chunks_embedding_status_sync,
    rebuild_all_chunks_fts_sync,
    upsert_chunk_vectors_sync,
)
from app.services.model_client import ModelClientService, VlmEntityHint
from app.services.reference_protocol import extract_gamelore_references

logger = logging.getLogger("gamelorehub.job_manager")

_VECTOR_ONLY_ERROR_PREFIX = "VLM 画面描述已保存，但向量写入失败："


def validate_job_id(job_id: str) -> str:
    """Validate canonical lowercase UUID format for a jobId."""
    if not isinstance(job_id, str) or not UUID_LOWER_RE.fullmatch(job_id):
        raise BadRequestError(
            "非法的 jobId 格式，必须为标准小写 UUID",
            code="INVALID_JOB_ID",
            details={"jobId": job_id},
        )
    return job_id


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


def _parse_error_log(
    raw: str | None,
) -> tuple[list[JobItemErrorResponse], list[str], list[str]]:
    """Parse structured JSON error_log entries (with plain-text fallback)."""
    if not raw or not raw.strip():
        return [], [], []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return (
            [JobItemErrorResponse(assetId=None, documentId=None, label="", error=raw.strip())],
            [],
            [],
        )

    if not isinstance(parsed, list):
        return (
            [JobItemErrorResponse(assetId=None, documentId=None, label="", error=raw.strip())],
            [],
            [],
        )

    errors: list[JobItemErrorResponse] = []
    failed_asset_ids: list[str] = []
    failed_document_ids: list[str] = []
    seen_asset_ids: set[str] = set()
    seen_doc_ids: set[str] = set()
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        raw_aid = entry.get("assetId")
        aid = str(raw_aid) if isinstance(raw_aid, str) and raw_aid.strip() else None
        raw_did = entry.get("documentId")
        did = str(raw_did) if isinstance(raw_did, str) and raw_did.strip() else None
        label = str(entry.get("label") or "")
        err_msg = str(entry.get("error") or "")
        if not err_msg:
            continue
        errors.append(
            JobItemErrorResponse(assetId=aid, documentId=did, label=label, error=err_msg)
        )
        if aid and aid not in seen_asset_ids:
            seen_asset_ids.add(aid)
            failed_asset_ids.append(aid)
        if did and did not in seen_doc_ids:
            seen_doc_ids.add(did)
            failed_document_ids.append(did)
    return errors, failed_asset_ids, failed_document_ids


def _append_error_log(raw: str | None, entry: dict[str, Any]) -> str:
    entries: list[dict[str, Any]] = []
    if raw and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                entries = [item for item in parsed if isinstance(item, dict)]
        except json.JSONDecodeError:
            entries = [{"assetId": None, "label": "", "error": raw.strip()}]
    entries.append(entry)
    return json.dumps(entries, ensure_ascii=False)


def _row_to_job_response(row: sqlite3.Row) -> JobResponse:
    total = int(row["total"])
    done = int(row["done"])
    failed = int(row["failed"])
    processed = done + failed
    status: JobStatus = row["status"]
    if total > 0:
        progress = min(100, int(round((processed / total) * 100)))
    elif status == "done":
        progress = 100
    else:
        progress = 0

    raw_error_log = str(row["error_log"] or "")
    errors, failed_asset_ids, failed_document_ids = _parse_error_log(raw_error_log)
    return JobResponse(
        id=str(row["id"]),
        type=row["type"],
        status=status,
        total=total,
        done=done,
        failed=failed,
        processed=processed,
        progress=progress,
        message=str(row["message"] or ""),
        errorLog=raw_error_log,
        errors=errors,
        failedAssetIds=failed_asset_ids,
        failedDocumentIds=failed_document_ids,
        createdAt=str(row["created_at"]),
        updatedAt=str(row["updated_at"]),
    )


def _merge_vlm_tags(existing_tags: list[str], suggested_tags: list[str]) -> list[str]:
    """Additively merge VLM suggested tags onto existing manual tags without overwriting."""
    merged = list(existing_tags)
    seen = {tag.casefold() for tag in merged}
    for tag in suggested_tags:
        cleaned = tag.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        if len(merged) >= MAX_TAGS_COUNT:
            break
        seen.add(key)
        merged.append(cleaned)
    return normalize_tags(merged)


@dataclass(frozen=True, slots=True)
class DocIngestTaskSpec:
    """Single document queued for background parsing, chunking, and indexing."""

    document_id: str
    title: str
    source_filename: str
    source_format: DocumentFormat
    raw_filename: str
    json_mapping: JsonFieldMapping | None = None
    chunk_size: int = DEFAULT_CHUNK_SIZE
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP
    min_chunk_size: int = DEFAULT_MIN_CHUNK_SIZE
    is_reparse: bool = False


@dataclass(slots=True)
class _RunningJob:
    """In-memory handle tracking an active asyncio background job for a game."""

    job_id: str
    game_id: str
    job_type: JobType
    asset_ids: list[str] = field(default_factory=list)
    document_ids: list[str] = field(default_factory=list)
    overwrite_manual: bool = False
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


class JobManager:
    """Coordinates per-game background jobs, concurrency limits, cancellation, and recovery."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        model_client: ModelClientService,
        vector_service: AssetVectorService,
        lore_vector_service: LoreVectorService,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._model_client = model_client
        self._vector_service = vector_service
        self._lore_vector_service = lore_vector_service

        self._lock = asyncio.Lock()
        self._active_jobs: dict[str, dict[str, _RunningJob]] = {}
        self._recovered_games: set[str] = set()
        self._registered_hook_contexts: set[int] = set()

        # Global concurrency gate for VLM calls (honors Settings.vlm.concurrency dynamically).
        self._vlm_cond = asyncio.Condition()
        self._vlm_in_flight = 0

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
        await self._ensure_game_recovered(ctx)
        self._ensure_cancel_hook(ctx)
        return safe_id, record, ctx

    def _ensure_cancel_hook(self, ctx: GameContext) -> None:
        ctx_key = id(ctx)
        if ctx_key in self._registered_hook_contexts:
            return
        self._registered_hook_contexts.add(ctx_key)

        async def _on_context_close() -> None:
            self._registered_hook_contexts.discard(ctx_key)
            await self.cancel_game_jobs(ctx.game_id)

        ctx.register_cancel_hook(_on_context_close)

    async def _ensure_game_recovered(self, ctx: GameContext) -> None:
        """Mark stale queued/running jobs & assets from a prior process restart as error."""
        if ctx.game_id in self._recovered_games:
            return
        async with self._lock:
            if ctx.game_id in self._recovered_games:
                return
            now = utc_now_iso()

            def _recover_sync(conn: sqlite3.Connection) -> tuple[int, int, int]:
                job_cur = conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'error',
                        message = CASE
                            WHEN message != '' THEN message || '（服务重启导致中断，请重新发起）'
                            ELSE '服务重启导致任务中断，请重新发起'
                        END,
                        updated_at = ?
                    WHERE status IN ('queued', 'running')
                    """,
                    (now,),
                )
                asset_cur = conn.execute(
                    """
                    UPDATE assets
                    SET vlm_status = 'error',
                        vlm_error = '服务重启导致打标中断，可点击重试',
                        updated_at = ?
                    WHERE vlm_status IN ('queued', 'running')
                    """,
                    (now,),
                )
                doc_cur = conn.execute(
                    """
                    UPDATE documents
                    SET status = 'error',
                        error_message = '服务重启导致文档解析中断，请重新导入',
                        updated_at = ?
                    WHERE status IN ('pending', 'indexing')
                    """,
                    (now,),
                )
                return job_cur.rowcount, asset_cur.rowcount, doc_cur.rowcount

            recovered_jobs, recovered_assets, recovered_docs = await ctx.run_write(_recover_sync)
            self._recovered_games.add(ctx.game_id)
            if recovered_jobs or recovered_assets or recovered_docs:
                logger.info(
                    "Recovered stale background state for game %s (jobs=%d, assets=%d, docs=%d)",
                    ctx.game_id,
                    recovered_jobs,
                    recovered_assets,
                    recovered_docs,
                )

    async def list_jobs(
        self,
        game_id: str,
        *,
        job_type: JobType | None = None,
        status: JobStatus | None = None,
        limit: int = 20,
    ) -> JobListResponse:
        """List recent background jobs for a single game."""
        _safe_id, _record, ctx = await self._resolve_game_context(game_id)

        def _query(conn: sqlite3.Connection) -> JobListResponse:
            clauses: list[str] = []
            params: list[Any] = []
            if job_type is not None:
                clauses.append("type = ?")
                params.append(job_type)
            if status is not None:
                clauses.append("status = ?")
                params.append(status)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

            total = int(
                conn.execute(f"SELECT COUNT(*) FROM jobs {where_sql}", params).fetchone()[0]
            )
            active_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')"
                ).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                FROM jobs
                {where_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()
            return JobListResponse(
                items=[_row_to_job_response(r) for r in rows],
                total=total,
                activeCount=active_count,
            )

        return await ctx.run_read(_query)

    async def get_job(self, game_id: str, job_id: str) -> JobResponse:
        """Fetch a single job snapshot inside a game's knowledge.db."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_job_id = validate_job_id(job_id)

        def _fetch(conn: sqlite3.Connection) -> JobResponse:
            row = conn.execute(
                """
                SELECT
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                FROM jobs
                WHERE id = ?
                """,
                (safe_job_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到后台任务：{safe_job_id}",
                    code="JOB_NOT_FOUND",
                    details={"gameId": safe_game_id, "jobId": safe_job_id},
                )
            return _row_to_job_response(row)

        return await ctx.run_read(_fetch)

    async def enqueue_vlm_batch(
        self,
        game_id: str,
        payload: VlmBatchRequest,
    ) -> VlmBatchResponse:
        """Validate VLM config, select eligible assets, create a job, and launch VLM worker."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        vlm_cfg = await self._model_client.get_vlm_config()
        concurrency = max(1, min(16, vlm_cfg.concurrency))

        def _prepare(
            conn: sqlite3.Connection,
        ) -> tuple[JobResponse | None, list[str], int, int, int, list[str]]:
            skipped_done = 0
            skipped_protected = 0
            skipped_in_progress = 0
            missing_ids: list[str] = []
            queued_ids: list[str] = []

            if payload.assetIds is not None:
                target_ids = payload.assetIds
                placeholders = ", ".join("?" for _ in target_ids)
                rows = conn.execute(
                    f"""
                    SELECT id, vlm_status, vlm_caption, vlm_caption_source
                    FROM assets
                    WHERE id IN ({placeholders})
                    """,
                    target_ids,
                ).fetchall()
                row_map = {str(r["id"]): r for r in rows}
                missing_ids = [aid for aid in target_ids if aid not in row_map]

                for aid in target_ids:
                    row = row_map.get(aid)
                    if row is None:
                        continue
                    st = str(row["vlm_status"])
                    has_caption = bool(str(row["vlm_caption"] or "").strip())
                    source = str(row["vlm_caption_source"] or "none")
                    if st in ("queued", "running"):
                        skipped_in_progress += 1
                        continue
                    if payload.onlyFailed and st != "error":
                        if st == "done":
                            skipped_done += 1
                        continue
                    if not payload.force:
                        if has_caption and source in ("manual", "imported"):
                            skipped_protected += 1
                            continue
                        if st == "done":
                            skipped_done += 1
                            continue
                    else:
                        if (
                            has_caption
                            and source == "manual"
                            and not payload.overwriteManual
                        ):
                            skipped_protected += 1
                            continue
                    queued_ids.append(aid)
            else:
                # onlyFailed=True without explicit assetIds -> retry failed assets in the game.
                rows = conn.execute(
                    """
                    SELECT id, vlm_caption, vlm_caption_source
                    FROM assets
                    WHERE vlm_status = 'error'
                    ORDER BY updated_at DESC, id ASC
                    """
                ).fetchall()
                for r in rows:
                    has_caption = bool(str(r["vlm_caption"] or "").strip())
                    source = str(r["vlm_caption_source"] or "none")
                    if (
                        has_caption
                        and source == "manual"
                        and not payload.overwriteManual
                    ):
                        skipped_protected += 1
                        continue
                    queued_ids.append(str(r["id"]))

            if not queued_ids:
                return (
                    None,
                    [],
                    skipped_done,
                    skipped_protected,
                    skipped_in_progress,
                    missing_ids,
                )

            now = utc_now_iso()
            job_id = str(uuid.uuid4())
            q_placeholders = ", ".join("?" for _ in queued_ids)
            conn.execute(
                f"""
                UPDATE assets
                SET vlm_status = 'queued', vlm_error = NULL, updated_at = ?
                WHERE id IN ({q_placeholders})
                """,
                [now, *queued_ids],
            )
            init_msg = f"已加入语义打标队列，共 {len(queued_ids)} 张素材（并发上限 {concurrency}）"
            conn.execute(
                """
                INSERT INTO jobs (
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                ) VALUES (?, 'vlm_batch', 'queued', ?, 0, 0, ?, '', ?, ?)
                """,
                (job_id, len(queued_ids), init_msg, now, now),
            )
            job_row = conn.execute(
                """
                SELECT
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                FROM jobs
                WHERE id = ?
                """,
                (job_id,),
            ).fetchone()
            assert job_row is not None
            return (
                _row_to_job_response(job_row),
                queued_ids,
                skipped_done,
                skipped_protected,
                skipped_in_progress,
                missing_ids,
            )

        (
            job,
            queued_ids,
            skipped_done,
            skipped_protected,
            skipped_in_progress,
            missing_ids,
        ) = await ctx.run_write(_prepare)

        if job is None or not queued_ids:
            parts: list[str] = []
            if skipped_protected > 0:
                parts.append(
                    f"{skipped_protected} 张含人工精修/外部导入描述（受保护未覆盖）"
                )
            if skipped_done > 0:
                parts.append(f"{skipped_done} 张已打标（未勾选覆盖）")
            if skipped_in_progress > 0:
                parts.append(f"{skipped_in_progress} 张正在队列中")
            if missing_ids:
                parts.append(f"{len(missing_ids)} 张不存在")
            summary = (
                f"没有需要执行打标的素材（跳过：{'，'.join(parts)}）"
                if parts
                else "当前没有需要执行 VLM 语义打标的素材"
            )
            return VlmBatchResponse(
                jobId=None,
                job=None,
                queuedCount=0,
                queuedAssetIds=[],
                skippedDoneCount=skipped_done,
                skippedProtectedCount=skipped_protected,
                skippedInProgressCount=skipped_in_progress,
                missingAssetIds=missing_ids,
                message=summary,
            )

        running = _RunningJob(
            job_id=job.id,
            game_id=safe_game_id,
            job_type="vlm_batch",
            asset_ids=queued_ids,
            overwrite_manual=payload.overwriteManual,
        )
        await self._register_running_job(running)
        running.task = asyncio.create_task(
            self._run_vlm_batch_job(
                running=running,
                ctx=ctx,
                game_record=game_record,
                concurrency=concurrency,
            ),
            name=f"vlm-batch-{safe_game_id[:8]}-{job.id[:8]}",
        )

        skip_notes: list[str] = []
        if skipped_protected > 0:
            skip_notes.append(f"{skipped_protected} 张受保护描述")
        if skipped_done > 0:
            skip_notes.append(f"{skipped_done} 张已打标素材")
        msg = f"已启动批量语义打标任务，共 {len(queued_ids)} 张素材"
        if skip_notes:
            msg += f"（已跳过 {'、'.join(skip_notes)}）"
        return VlmBatchResponse(
            jobId=job.id,
            job=job,
            queuedCount=len(queued_ids),
            queuedAssetIds=queued_ids,
            skippedDoneCount=skipped_done,
            skippedProtectedCount=skipped_protected,
            skippedInProgressCount=skipped_in_progress,
            missingAssetIds=missing_ids,
            message=msg,
        )

    async def is_document_ingesting(self, game_id: str, document_id: str) -> bool:
        """Return True if an active in-memory doc_ingest job currently targets document_id."""
        async with self._lock:
            game_jobs = self._active_jobs.get(game_id, {})
            return any(
                j.job_type == "doc_ingest" and document_id in j.document_ids
                for j in game_jobs.values()
            )

    async def enqueue_rebuild_vectors(self, game_id: str) -> ReindexResponse:
        """Start a background rebuild_vectors job to recreate BOTH chunks_vec and assets_vec."""
        safe_game_id, _game_record, ctx = await self._resolve_game_context(game_id)
        emb_cfg = await self._model_client.get_embedding_config()
        is_multimodal = emb_cfg.protocol == "vllm_multimodal"

        async with self._lock:
            existing = self._active_jobs.get(safe_game_id, {})
            if any(j.job_type == "rebuild_vectors" for j in existing.values()):
                raise ConflictError(
                    "当前游戏已有正在执行的向量索引重建任务，请等待完成",
                    code="REINDEX_ALREADY_RUNNING",
                    details={"gameId": safe_game_id},
                )

        def _create_job(
            conn: sqlite3.Connection,
        ) -> tuple[JobResponse, list[ChunkVectorInput], list[AssetVectorInput]]:
            all_chunk_inputs = load_chunk_vector_inputs_sync(conn)
            indexable_chunks = [item for item in all_chunk_inputs if item.text]
            all_asset_inputs = load_asset_vector_inputs_sync(conn, asset_ids=None)
            indexable_assets = (
                [item for item in all_asset_inputs if item.storage_name or item.text]
                if is_multimodal
                else [item for item in all_asset_inputs if item.text]
            )
            total_items = len(indexable_chunks) + len(indexable_assets)

            now = utc_now_iso()
            job_id = str(uuid.uuid4())
            if total_items > 0:
                init_msg = (
                    f"准备重建全库向量索引（{len(indexable_chunks)} 条剧情切片 + "
                    f"{len(indexable_assets)} 张视觉素材）"
                )
            else:
                init_msg = "准备重新初始化全库向量索引表结构"

            conn.execute(
                """
                INSERT INTO jobs (
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                ) VALUES (?, 'rebuild_vectors', 'queued', ?, 0, 0, ?, '', ?, ?)
                """,
                (job_id, total_items, init_msg, now, now),
            )
            row = conn.execute(
                """
                SELECT
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                FROM jobs
                WHERE id = ?
                """,
                (job_id,),
            ).fetchone()
            assert row is not None
            return _row_to_job_response(row), indexable_chunks, indexable_assets

        job, chunk_inputs, asset_inputs = await ctx.run_write(_create_job)

        running = _RunningJob(
            job_id=job.id,
            game_id=safe_game_id,
            job_type="rebuild_vectors",
            asset_ids=[item.asset_id for item in asset_inputs],
            document_ids=list(dict.fromkeys(item.document_id for item in chunk_inputs)),
        )
        await self._register_running_job(running)
        running.task = asyncio.create_task(
            self._run_rebuild_vectors_job(
                running=running,
                ctx=ctx,
                chunk_inputs=chunk_inputs,
                asset_inputs=asset_inputs,
            ),
            name=f"reindex-{safe_game_id[:8]}-{job.id[:8]}",
        )
        return ReindexResponse(jobId=job.id, job=job)

    async def cancel_job(self, game_id: str, job_id: str) -> JobResponse:
        """Cancel a queued or running background job and reset unfinished asset states."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_job_id = validate_job_id(job_id)

        async with self._lock:
            running = self._active_jobs.get(safe_game_id, {}).get(safe_job_id)

        if running is not None:
            running.cancel_event.set()
            async with self._vlm_cond:
                self._vlm_cond.notify_all()
            if running.task is not None and not running.task.done():
                running.task.cancel()
                try:
                    await running.task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            return await self.get_job(safe_game_id, safe_job_id)

        # Not actively running in memory; check DB state and mark cancelled if still queued/running.
        def _cancel_db_only(conn: sqlite3.Connection) -> JobResponse:
            row = conn.execute(
                """
                SELECT
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                FROM jobs
                WHERE id = ?
                """,
                (safe_job_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到后台任务：{safe_job_id}",
                    code="JOB_NOT_FOUND",
                    details={"gameId": safe_game_id, "jobId": safe_job_id},
                )
            if row["status"] in ("queued", "running"):
                now = utc_now_iso()
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'cancelled', message = '任务已手动取消', updated_at = ?
                    WHERE id = ?
                    """,
                    (now, safe_job_id),
                )
                row = conn.execute(
                    """
                    SELECT
                        id, type, status, total, done, failed,
                        message, error_log, created_at, updated_at
                    FROM jobs
                    WHERE id = ?
                    """,
                    (safe_job_id,),
                ).fetchone()
                assert row is not None
            return _row_to_job_response(row)

        return await ctx.run_write(_cancel_db_only)

    async def cancel_game_jobs(self, game_id: str) -> None:
        """Cancel and await all running background jobs for a game (used on game deletion/close)."""
        async with self._lock:
            jobs = list(self._active_jobs.get(game_id, {}).values())
            self._recovered_games.discard(game_id)

        if not jobs:
            return

        for job in jobs:
            job.cancel_event.set()
        async with self._vlm_cond:
            self._vlm_cond.notify_all()

        tasks: list[asyncio.Task[None]] = []
        for job in jobs:
            if job.task is not None and not job.task.done():
                job.task.cancel()
                tasks.append(job.task)

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self) -> None:
        """Cancel and drain all active jobs across all games on FastAPI shutdown."""
        async with self._lock:
            game_ids = list(self._active_jobs.keys())
        for gid in game_ids:
            await self.cancel_game_jobs(gid)

    # ---- Internal registry & concurrency helpers ----

    async def _register_running_job(self, running: _RunningJob) -> None:
        async with self._lock:
            self._active_jobs.setdefault(running.game_id, {})[running.job_id] = running

    async def _unregister_running_job(self, running: _RunningJob) -> None:
        async with self._lock:
            game_jobs = self._active_jobs.get(running.game_id)
            if game_jobs is not None:
                game_jobs.pop(running.job_id, None)
                if not game_jobs:
                    self._active_jobs.pop(running.game_id, None)

    async def _acquire_vlm_slot(
        self,
        *,
        limit: int,
        cancel_event: asyncio.Event,
    ) -> bool:
        async with self._vlm_cond:
            while self._vlm_in_flight >= limit and not cancel_event.is_set():
                await self._vlm_cond.wait()
            if cancel_event.is_set():
                return False
            self._vlm_in_flight += 1
            return True

    async def _release_vlm_slot(self) -> None:
        async with self._vlm_cond:
            if self._vlm_in_flight > 0:
                self._vlm_in_flight -= 1
            self._vlm_cond.notify_all()

    async def _safe_run_write(
        self,
        ctx: GameContext,
        fn: Any,
    ) -> Any:
        """Execute a DB write, swallowing GAME_CONTEXT_CLOSED when the game is shutting down."""
        if ctx.is_closed:
            return None
        try:
            return await ctx.run_write(fn)
        except NotFoundError as exc:
            if exc.code in ("GAME_CONTEXT_CLOSED", "GAME_STORAGE_NOT_FOUND"):
                return None
            raise

    # ---- Background worker implementations ----

    async def _run_vlm_batch_job(
        self,
        *,
        running: _RunningJob,
        ctx: GameContext,
        game_record: GameRecord,
        concurrency: int,
    ) -> None:
        job_id = running.job_id
        asset_ids = list(running.asset_ids)
        total = len(asset_ids)
        worker_tasks: list[asyncio.Task[None]] = []

        try:
            if running.cancel_event.is_set():
                await self._finalize_cancelled_vlm_job(ctx, job_id=job_id, asset_ids=asset_ids)
                return

            await self._safe_run_write(
                ctx,
                lambda conn: conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'running',
                        message = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (f"正在并发执行语义打标（0/{total}）", utc_now_iso(), job_id),
                ),
            )

            if running.cancel_event.is_set():
                await self._finalize_cancelled_vlm_job(ctx, job_id=job_id, asset_ids=asset_ids)
                return

            worker_tasks = [
                asyncio.create_task(
                    self._process_single_vlm_asset(
                        running=running,
                        ctx=ctx,
                        game_record=game_record,
                        asset_id=aid,
                        concurrency=concurrency,
                    )
                )
                for aid in asset_ids
            ]

            await asyncio.gather(*worker_tasks)

            if running.cancel_event.is_set():
                await self._finalize_cancelled_vlm_job(ctx, job_id=job_id, asset_ids=asset_ids)
                return

            await self._finalize_vlm_job(ctx, job_id=job_id)
        except asyncio.CancelledError:
            running.cancel_event.set()
            async with self._vlm_cond:
                self._vlm_cond.notify_all()
            for wt in worker_tasks:
                if not wt.done():
                    wt.cancel()
            if worker_tasks:
                await asyncio.gather(*worker_tasks, return_exceptions=True)
            await self._finalize_cancelled_vlm_job(ctx, job_id=job_id, asset_ids=asset_ids)
            return
        except Exception as exc:
            err_msg = f"后台任务异常中止：{exc}"
            logger.exception("Unexpected crash in VLM batch job %s: %s", job_id, exc)
            await self._safe_run_write(
                ctx,
                lambda conn: self._mark_job_unexpected_error_sync(
                    conn,
                    job_id=job_id,
                    asset_ids=asset_ids,
                    error_text=err_msg,
                ),
            )
        finally:
            await self._unregister_running_job(running)

    async def _process_single_vlm_asset(
        self,
        *,
        running: _RunningJob,
        ctx: GameContext,
        game_record: GameRecord,
        asset_id: str,
        concurrency: int,
    ) -> None:
        if running.cancel_event.is_set() or ctx.is_closed:
            return

        acquired = await self._acquire_vlm_slot(
            limit=concurrency,
            cancel_event=running.cancel_event,
        )
        if not acquired:
            return

        original_name = asset_id
        try:
            if running.cancel_event.is_set() or ctx.is_closed:
                return

            def _claim_asset(
                conn: sqlite3.Connection,
            ) -> tuple[str, str, list[VlmEntityHint]] | None:
                row = conn.execute(
                    "SELECT original_name, storage_name FROM assets WHERE id = ?",
                    (asset_id,),
                ).fetchone()
                if row is None:
                    return None
                now = utc_now_iso()
                conn.execute(
                    """
                    UPDATE assets
                    SET vlm_status = 'running', vlm_error = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, asset_id),
                )
                binding_rows = conn.execute(
                    """
                    SELECT
                        ae.asset_role, ae.note,
                        e.name AS entity_name, e.type AS entity_type,
                        e.aliases_json AS entity_aliases_json
                    FROM asset_entities ae
                    INNER JOIN entities e ON e.id = ae.entity_id
                    WHERE ae.asset_id = ?
                    ORDER BY ae.sort_order ASC, ae.created_at ASC
                    """,
                    (asset_id,),
                ).fetchall()
                hints = [
                    VlmEntityHint(
                        name=str(br["entity_name"]),
                        entity_type=str(br["entity_type"]),
                        asset_role=str(br["asset_role"]),
                        aliases=tuple(_parse_json_str_list(br["entity_aliases_json"])),
                        note=str(br["note"]),
                    )
                    for br in binding_rows
                ]
                return str(row["original_name"]), str(row["storage_name"]), hints

            claimed = await self._safe_run_write(ctx, _claim_asset)
            if claimed is None:
                # Asset was deleted while queued or game context closed.
                if not ctx.is_closed and not running.cancel_event.is_set():
                    await self._safe_run_write(
                        ctx,
                        lambda conn: self._record_vlm_asset_failure_sync(
                            conn,
                            job_id=running.job_id,
                            asset_id=asset_id,
                            original_name=asset_id,
                            error_message="素材在打标前已被删除",
                            update_asset=False,
                        ),
                    )
                return

            original_name, storage_name, entity_hints = claimed
            asset_path = ctx.resolve_subpath("assets", storage_name)

            # 1. Decode and downscale to <=1024px RGB JPEG off the event loop.
            jpeg_bytes = await asyncio.to_thread(prepare_image_for_vlm, asset_path)

            if running.cancel_event.is_set() or ctx.is_closed:
                return

            # 2. Invoke OpenAI-compatible VLM endpoint.
            vlm_result = await self._model_client.caption_image(
                image_bytes=jpeg_bytes,
                mime_type="image/jpeg",
                game_name=game_record.name,
                art_style_anchor=game_record.art_style_anchor,
                bound_entities=entity_hints,
            )

            # 3. Persist caption & merged tags before embedding so VLM output is never lost.
            # Guard against concurrent manual edits made while this VLM request was in flight.
            def _save_caption(conn: sqlite3.Connection) -> bool:
                row = conn.execute(
                    "SELECT tags_json, vlm_caption, vlm_caption_source FROM assets WHERE id = ?",
                    (asset_id,),
                ).fetchone()
                if row is None:
                    return False
                existing_tags = _parse_json_str_list(row["tags_json"])
                merged_tags = _merge_vlm_tags(existing_tags, vlm_result.suggested_tags)
                now = utc_now_iso()
                existing_caption = str(row["vlm_caption"] or "")
                existing_source = str(row["vlm_caption_source"] or "none")
                if (
                    existing_source == "manual"
                    and existing_caption.strip()
                    and not running.overwrite_manual
                ):
                    conn.execute(
                        """
                        UPDATE assets
                        SET tags_json = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            json.dumps(merged_tags, ensure_ascii=False),
                            now,
                            asset_id,
                        ),
                    )
                    return True

                conn.execute(
                    """
                    UPDATE assets
                    SET vlm_caption = ?,
                        vlm_caption_source = 'vlm',
                        tags_json = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        vlm_result.caption,
                        json.dumps(merged_tags, ensure_ascii=False),
                        now,
                        asset_id,
                    ),
                )
                return True

            saved = await self._safe_run_write(ctx, _save_caption)
            if not saved:
                return

            # 4. Compute Embedding and upsert into assets_vec.
            try:
                await self._vector_service.sync_assets(
                    running.game_id,
                    [asset_id],
                    strict=True,
                )
            except AppError as vec_err:
                err_text = f"{_VECTOR_ONLY_ERROR_PREFIX}{vec_err.message}"
                await self._safe_run_write(
                    ctx,
                    lambda conn: self._record_vlm_asset_failure_sync(
                        conn,
                        job_id=running.job_id,
                        asset_id=asset_id,
                        original_name=original_name,
                        error_message=err_text,
                        update_asset=True,
                    ),
                )
                return

            # 5. Mark asset done & increment job done counter.
            await self._safe_run_write(
                ctx,
                lambda conn: self._record_vlm_asset_success_sync(
                    conn,
                    job_id=running.job_id,
                    asset_id=asset_id,
                ),
            )
        except asyncio.CancelledError:
            raise
        except AppError as exc:
            err_msg = exc.message
            logger.warning(
                "VLM tagging failed for asset %s (%s) in game %s: %s",
                asset_id,
                original_name,
                running.game_id,
                err_msg,
            )
            await self._safe_run_write(
                ctx,
                lambda conn: self._record_vlm_asset_failure_sync(
                    conn,
                    job_id=running.job_id,
                    asset_id=asset_id,
                    original_name=original_name,
                    error_message=err_msg,
                    update_asset=True,
                ),
            )
        except Exception as exc:
            err_msg = f"处理失败：{exc}"
            logger.exception(
                "Unexpected error during VLM tagging for asset %s in game %s",
                asset_id,
                running.game_id,
            )
            await self._safe_run_write(
                ctx,
                lambda conn: self._record_vlm_asset_failure_sync(
                    conn,
                    job_id=running.job_id,
                    asset_id=asset_id,
                    original_name=original_name,
                    error_message=err_msg,
                    update_asset=True,
                ),
            )
        finally:
            await self._release_vlm_slot()

    @staticmethod
    def _record_vlm_asset_success_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        asset_id: str,
    ) -> None:
        now = utc_now_iso()
        conn.execute(
            """
            UPDATE assets
            SET vlm_status = 'done', vlm_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, asset_id),
        )
        row = conn.execute(
            "SELECT total, done, failed FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return
        total = int(row["total"])
        new_done = int(row["done"]) + 1
        failed = int(row["failed"])
        processed = new_done + failed
        msg = (
            f"正在执行语义打标（{processed}/{total}，失败 {failed}）"
            if failed > 0
            else f"正在执行语义打标（{processed}/{total}）"
        )
        conn.execute(
            """
            UPDATE jobs
            SET done = ?, message = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_done, msg, now, job_id),
        )

    @staticmethod
    def _record_vlm_asset_failure_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        asset_id: str,
        original_name: str,
        error_message: str,
        update_asset: bool,
    ) -> None:
        now = utc_now_iso()
        if update_asset:
            conn.execute(
                """
                UPDATE assets
                SET vlm_status = 'error', vlm_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (error_message[:1000], now, asset_id),
            )
        row = conn.execute(
            "SELECT total, done, failed, error_log FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return
        total = int(row["total"])
        done = int(row["done"])
        new_failed = int(row["failed"]) + 1
        processed = done + new_failed
        next_log = _append_error_log(
            row["error_log"],
            {
                "assetId": asset_id,
                "label": original_name,
                "error": error_message[:1000],
            },
        )
        msg = f"正在执行语义打标（{processed}/{total}，失败 {new_failed}）"
        conn.execute(
            """
            UPDATE jobs
            SET failed = ?, message = ?, error_log = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_failed, msg, next_log, now, job_id),
        )

    async def _finalize_vlm_job(self, ctx: GameContext, *, job_id: str) -> None:
        def _finish(conn: sqlite3.Connection) -> None:
            row = conn.execute(
                "SELECT total, done, failed FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return
            total = int(row["total"])
            done = int(row["done"])
            failed = int(row["failed"])
            now = utc_now_iso()
            if done == 0 and failed > 0:
                status: JobStatus = "error"
                msg = f"语义打标全部失败（0/{total} 成功，{failed} 张失败，可展开查看原因并重试）"
            elif failed > 0:
                status = "done"
                msg = f"语义打标完成：{done}/{total} 张成功，{failed} 张失败（可一键重试失败项）"
            else:
                status = "done"
                msg = f"语义打标全部完成，共 {done}/{total} 张已入库向量索引"
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, message = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, msg, now, job_id),
            )

        await self._safe_run_write(ctx, _finish)
        if not ctx.is_closed:
            await ctx.checkpoint_wal()

    async def _finalize_cancelled_vlm_job(
        self,
        ctx: GameContext,
        *,
        job_id: str,
        asset_ids: list[str],
    ) -> None:
        def _cleanup(conn: sqlite3.Connection) -> None:
            now = utc_now_iso()
            if asset_ids:
                placeholders = ", ".join("?" for _ in asset_ids)
                # Reset queued/running assets cleanly without losing saved captions.
                conn.execute(
                    f"""
                    UPDATE assets
                    SET vlm_status = CASE
                            WHEN TRIM(vlm_caption) = '' THEN 'none'
                            ELSE 'error'
                        END,
                        vlm_error = CASE
                            WHEN TRIM(vlm_caption) = '' THEN NULL
                            ELSE '任务已手动取消，可点击重试'
                        END,
                        updated_at = ?
                    WHERE id IN ({placeholders})
                      AND vlm_status IN ('queued', 'running')
                    """,
                    [now, *asset_ids],
                )
            row = conn.execute(
                "SELECT total, done, failed FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return
            total = int(row["total"])
            done = int(row["done"])
            failed = int(row["failed"])
            msg = f"任务已取消（已完成 {done}/{total}，失败 {failed}）"
            conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled', message = ?, updated_at = ?
                WHERE id = ?
                """,
                (msg, now, job_id),
            )

        await self._safe_run_write(ctx, _cleanup)

    @staticmethod
    def _mark_job_unexpected_error_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        asset_ids: list[str],
        error_text: str,
    ) -> None:
        now = utc_now_iso()
        if asset_ids:
            placeholders = ", ".join("?" for _ in asset_ids)
            conn.execute(
                f"""
                UPDATE assets
                SET vlm_status = 'error', vlm_error = ?, updated_at = ?
                WHERE id IN ({placeholders}) AND vlm_status IN ('queued', 'running')
                """,
                [error_text[:1000], now, *asset_ids],
            )
        conn.execute(
            """
            UPDATE jobs
            SET status = 'error', message = ?, updated_at = ?
            WHERE id = ?
            """,
            (error_text[:1000], now, job_id),
        )

    async def _run_rebuild_vectors_job(
        self,
        *,
        running: _RunningJob,
        ctx: GameContext,
        chunk_inputs: list[ChunkVectorInput],
        asset_inputs: list[AssetVectorInput],
    ) -> None:
        job_id = running.job_id
        total_chunks = len(chunk_inputs)
        total_assets = len(asset_inputs)
        total = total_chunks + total_assets

        try:
            if running.cancel_event.is_set():
                await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
                return

            await self._safe_run_write(
                ctx,
                lambda conn: conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'running',
                        message = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        (
                            f"正在重建全库向量索引（0/{total}："
                            f"{total_chunks} 条切片 + {total_assets} 张素材）"
                        )
                        if total > 0
                        else "正在校验维度并重新初始化向量表",
                        utc_now_iso(),
                        job_id,
                    ),
                ),
            )

            emb_cfg = await self._model_client.get_embedding_config()
            target_protocol: EmbeddingProtocol = emb_cfg.protocol

            if total == 0:
                if emb_cfg.dimensions is not None:
                    target_dim = emb_cfg.dimensions
                    target_model = emb_cfg.model
                else:
                    _, probe_meta = await self._model_client.embed_text(
                        "GameLoreHub reindex probe",
                        is_query=False,
                        task="general",
                    )
                    target_dim = probe_meta.dimension
                    target_model = probe_meta.model
                    target_protocol = probe_meta.protocol

                await self._safe_run_write(
                    ctx,
                    lambda conn: self._recreate_and_finish_empty_reindex_sync(
                        conn,
                        job_id=job_id,
                        embedding_dim=target_dim,
                        embedding_model=target_model,
                        embedding_protocol=target_protocol,
                    ),
                )
                if not ctx.is_closed:
                    await ctx.checkpoint_wal()
                return

            recreated = False
            target_dim: int | None = None
            target_model = emb_cfg.model
            done_count = 0
            failed_count = 0
            chunk_done_count = 0
            asset_done_count = 0

            def _ensure_recreated_sync(
                conn: sqlite3.Connection,
                *,
                cur_dim: int,
                cur_model: str,
                cur_protocol: EmbeddingProtocol = target_protocol,
            ) -> None:
                nonlocal recreated
                if recreated:
                    return
                recreate_vector_tables_sync(
                    conn,
                    embedding_dim=cur_dim,
                    embedding_model=cur_model,
                    embedding_protocol=cur_protocol,
                )
                # Also refresh chunks_fts cleanly so legacy pre-FTS chunks are fully indexed.
                rebuild_all_chunks_fts_sync(conn)
                if chunk_inputs:
                    mark_chunks_embedding_status_sync(
                        conn,
                        [item.chunk_id for item in chunk_inputs],
                        "pending",
                    )
                recreated = True

            def _validate_emb_dim(actual_dim: int, model_name: str) -> None:
                nonlocal target_dim, target_model
                target_model = model_name
                if emb_cfg.dimensions is not None and actual_dim != emb_cfg.dimensions:
                    raise ConflictError(
                        f"全局 Embedding 配置维度为 {emb_cfg.dimensions}，但模型实测输出为 "
                        f"{actual_dim} 维，请先在「模型与系统设置」重新探测并保存维度",
                        code="EMBEDDING_DIM_MISMATCH",
                    )
                if target_dim is None:
                    target_dim = actual_dim
                elif actual_dim != target_dim:
                    raise ConflictError(
                        f"重建过程中 Embedding 返回维度不一致（{target_dim} vs {actual_dim}）",
                        code="EMBEDDING_DIM_MISMATCH",
                    )

            batch_size = max(EMBEDDING_BATCH_SIZE, emb_cfg.concurrency)

            # Phase 1: Rebuild chunks_vec (and chunks_fts).
            for start in range(0, total_chunks, batch_size):
                if running.cancel_event.is_set() or ctx.is_closed:
                    await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
                    return

                batch = chunk_inputs[start : start + batch_size]
                batch_vectors: dict[str, list[float]] = {}
                batch_failed_ids: list[str] = []
                batch_errors: list[dict[str, Any]] = []

                try:
                    batch_res = await self._model_client.embed_texts(
                        [item.text for item in batch],
                        is_query=False,
                        task="lore",
                    )
                    _validate_emb_dim(batch_res.dimension, batch_res.model)
                    for item, vec in zip(batch, batch_res.vectors, strict=True):
                        batch_vectors[item.chunk_id] = vec
                except ConflictError:
                    raise
                except AppError as batch_err:
                    logger.warning(
                        "Chunk batch embedding failed during reindex %s, falling back per item: %s",
                        job_id,
                        batch_err.message,
                    )
                    for item in batch:
                        if running.cancel_event.is_set() or ctx.is_closed:
                            await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
                            return
                        try:
                            vec, meta = await self._model_client.embed_text(
                                item.text,
                                is_query=False,
                                task="lore",
                            )
                            _validate_emb_dim(meta.dimension, meta.model)
                            batch_vectors[item.chunk_id] = vec
                        except ConflictError:
                            raise
                        except AppError as item_err:
                            batch_failed_ids.append(item.chunk_id)
                            label = (
                                f"{item.document_title} #{item.seq_index + 1}"
                                if item.document_title
                                else f"切片 #{item.seq_index + 1}"
                            )
                            batch_errors.append(
                                {
                                    "documentId": item.document_id,
                                    "label": label,
                                    "error": item_err.message[:1000],
                                }
                            )

                def _apply_chunk_batch(
                    conn: sqlite3.Connection,
                    *,
                    cur_vectors: dict[str, list[float]] = batch_vectors,
                    cur_failed_ids: list[str] = batch_failed_ids,
                    cur_errors: list[dict[str, Any]] = batch_errors,
                    cur_dim: int | None = target_dim,
                    cur_model: str = target_model,
                    cur_protocol: EmbeddingProtocol = target_protocol,
                    prev_done: int = done_count,
                    prev_failed: int = failed_count,
                    prev_chunk_done: int = chunk_done_count,
                ) -> tuple[int, int, int]:
                    now = utc_now_iso()
                    written = 0
                    if cur_vectors and cur_dim is not None:
                        _ensure_recreated_sync(
                            conn,
                            cur_dim=cur_dim,
                            cur_model=cur_model,
                            cur_protocol=cur_protocol,
                        )
                        written = upsert_chunk_vectors_sync(
                            conn,
                            vectors_by_chunk_id=cur_vectors,
                            delete_ids=[],
                            embedding_dim=cur_dim,
                            embedding_model=cur_model,
                            embedding_protocol=cur_protocol,
                        )
                    if cur_failed_ids:
                        mark_chunks_embedding_status_sync(conn, cur_failed_ids, "error")

                    cur_done = prev_done + written
                    cur_failed = prev_failed + len(cur_errors)
                    cur_chunk_done = prev_chunk_done + written
                    row = conn.execute(
                        "SELECT error_log FROM jobs WHERE id = ?",
                        (job_id,),
                    ).fetchone()
                    err_log = row["error_log"] if row is not None else ""
                    for err_entry in cur_errors:
                        err_log = _append_error_log(err_log, err_entry)
                    processed = cur_done + cur_failed
                    msg = (
                        f"正在重建剧情切片向量（{processed}/{total}，失败 {cur_failed}）"
                        if cur_failed > 0
                        else f"正在重建剧情切片向量（{processed}/{total}）"
                    )
                    conn.execute(
                        """
                        UPDATE jobs
                        SET done = ?, failed = ?, message = ?, error_log = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (cur_done, cur_failed, msg, err_log, now, job_id),
                    )
                    return cur_done, cur_failed, cur_chunk_done

                updated_chunk = await self._safe_run_write(ctx, _apply_chunk_batch)
                if updated_chunk is None:
                    return
                done_count, failed_count, chunk_done_count = updated_chunk

            # Phase 2: Rebuild assets_vec.
            for start in range(0, total_assets, batch_size):
                if running.cancel_event.is_set() or ctx.is_closed:
                    await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
                    return

                batch = asset_inputs[start : start + batch_size]
                batch_vectors = {}
                batch_errors = []

                try:
                    if target_protocol == "vllm_multimodal":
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
                    else:
                        batch_res = await self._model_client.embed_texts(
                            [item.text for item in batch],
                            is_query=False,
                            task="assets",
                        )
                    _validate_emb_dim(batch_res.dimension, batch_res.model)
                    for item, vec in zip(batch, batch_res.vectors, strict=True):
                        batch_vectors[item.asset_id] = vec
                except ConflictError:
                    raise
                except AppError as batch_err:
                    logger.warning(
                        "Asset batch embedding failed during reindex %s, falling back per item: %s",
                        job_id,
                        batch_err.message,
                    )
                    for item in batch:
                        if running.cancel_event.is_set() or ctx.is_closed:
                            await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
                            return
                        try:
                            if target_protocol == "vllm_multimodal":
                                mm_item = await build_asset_multimodal_embedding_item(ctx, item)
                                vec, meta = await self._model_client.embed_multimodal_item(
                                    mm_item,
                                    is_query=False,
                                    task="assets",
                                )
                            else:
                                vec, meta = await self._model_client.embed_text(
                                    item.text,
                                    is_query=False,
                                    task="assets",
                                )
                            _validate_emb_dim(meta.dimension, meta.model)
                            batch_vectors[item.asset_id] = vec
                        except ConflictError:
                            raise
                        except AppError as item_err:
                            batch_errors.append(
                                {
                                    "assetId": item.asset_id,
                                    "label": item.original_name,
                                    "error": item_err.message[:1000],
                                }
                            )

                def _apply_asset_batch(
                    conn: sqlite3.Connection,
                    *,
                    cur_vectors: dict[str, list[float]] = batch_vectors,
                    cur_errors: list[dict[str, Any]] = batch_errors,
                    cur_dim: int | None = target_dim,
                    cur_model: str = target_model,
                    cur_protocol: EmbeddingProtocol = target_protocol,
                    prev_done: int = done_count,
                    prev_failed: int = failed_count,
                    prev_asset_done: int = asset_done_count,
                ) -> tuple[int, int, int]:
                    now = utc_now_iso()
                    written = 0
                    if cur_vectors and cur_dim is not None:
                        _ensure_recreated_sync(
                            conn,
                            cur_dim=cur_dim,
                            cur_model=cur_model,
                            cur_protocol=cur_protocol,
                        )
                        written = upsert_asset_vectors_sync(
                            conn,
                            vectors_by_asset_id=cur_vectors,
                            delete_ids=[],
                            embedding_dim=cur_dim,
                            embedding_model=cur_model,
                            embedding_protocol=cur_protocol,
                        )
                        vec_ids = list(cur_vectors.keys())
                        placeholders = ", ".join("?" for _ in vec_ids)
                        conn.execute(
                            f"""
                            UPDATE assets
                            SET vlm_status = 'done', vlm_error = NULL, updated_at = ?
                            WHERE id IN ({placeholders})
                              AND vlm_status = 'error'
                              AND vlm_error LIKE ?
                            """,
                            [now, *vec_ids, f"{_VECTOR_ONLY_ERROR_PREFIX}%"],
                        )

                    cur_done = prev_done + written
                    cur_failed = prev_failed + len(cur_errors)
                    cur_asset_done = prev_asset_done + written
                    row = conn.execute(
                        "SELECT error_log FROM jobs WHERE id = ?",
                        (job_id,),
                    ).fetchone()
                    err_log = row["error_log"] if row is not None else ""
                    for err_entry in cur_errors:
                        err_log = _append_error_log(err_log, err_entry)
                    processed = cur_done + cur_failed
                    msg = (
                        f"正在重建视觉素材向量（{processed}/{total}，失败 {cur_failed}）"
                        if cur_failed > 0
                        else f"正在重建视觉素材向量（{processed}/{total}）"
                    )
                    conn.execute(
                        """
                        UPDATE jobs
                        SET done = ?, failed = ?, message = ?, error_log = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (cur_done, cur_failed, msg, err_log, now, job_id),
                    )
                    return cur_done, cur_failed, cur_asset_done

                updated_asset = await self._safe_run_write(ctx, _apply_asset_batch)
                if updated_asset is None:
                    return
                done_count, failed_count, asset_done_count = updated_asset

            # Finalize rebuild job status.
            def _finish_reindex(conn: sqlite3.Connection) -> None:
                now = utc_now_iso()
                detail_parts: list[str] = []
                if total_chunks > 0:
                    detail_parts.append(f"{chunk_done_count} 条剧情切片")
                if total_assets > 0:
                    detail_parts.append(f"{asset_done_count} 张视觉素材")
                detail_summary = (
                    " + ".join(detail_parts) if detail_parts else f"{done_count} 条记录"
                )

                if done_count == 0 and failed_count > 0:
                    status: JobStatus = "error"
                    msg = f"全库向量索引重建失败（0/{total} 成功，{failed_count} 项失败）"
                elif failed_count > 0:
                    status = "done"
                    msg = (
                        f"全库向量索引重建完成（{target_dim} 维）：已写入 {detail_summary}，"
                        f"{failed_count} 项失败"
                    )
                else:
                    status = "done"
                    msg = f"全库向量索引重建完成（{target_dim} 维）：已写入 {detail_summary}"
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, msg, now, job_id),
                )

            await self._safe_run_write(ctx, _finish_reindex)
            if not ctx.is_closed:
                await ctx.checkpoint_wal()
        except asyncio.CancelledError:
            await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
            return
        except AppError as exc:
            err_msg = exc.message
            logger.warning("Reindex job %s failed: %s", job_id, err_msg)
            await self._safe_run_write(
                ctx,
                lambda conn: self._fail_reindex_job_sync(
                    conn,
                    job_id=job_id,
                    message=err_msg,
                ),
            )
        except Exception as exc:
            err_msg = f"向量索引重建异常中止：{exc}"
            logger.exception("Unexpected crash in reindex job %s: %s", job_id, exc)
            await self._safe_run_write(
                ctx,
                lambda conn: self._fail_reindex_job_sync(
                    conn,
                    job_id=job_id,
                    message=err_msg,
                ),
            )
        finally:
            await self._unregister_running_job(running)

    @staticmethod
    def _recreate_and_finish_empty_reindex_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        embedding_dim: int,
        embedding_model: str,
        embedding_protocol: EmbeddingProtocol = "openai_compatible",
    ) -> None:
        now = utc_now_iso()
        recreate_vector_tables_sync(
            conn,
            embedding_dim=embedding_dim,
            embedding_model=embedding_model,
            embedding_protocol=embedding_protocol,
        )
        conn.execute(
            """
            UPDATE jobs
            SET status = 'done',
                message = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                f"已按 {embedding_dim} 维重建向量索引表（当前暂无需要写入向量的素材）",
                now,
                job_id,
            ),
        )

    @staticmethod
    def _fail_reindex_job_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        message: str,
    ) -> None:
        now = utc_now_iso()
        row = conn.execute("SELECT error_log FROM jobs WHERE id = ?", (job_id,)).fetchone()
        err_log = _append_error_log(
            row["error_log"] if row is not None else "",
            {"assetId": None, "label": "向量索引重建", "error": message[:1000]},
        )
        conn.execute(
            """
            UPDATE jobs
            SET status = 'error', message = ?, error_log = ?, updated_at = ?
            WHERE id = ?
            """,
            (message[:1000], err_log, now, job_id),
        )

    async def enqueue_doc_ingest(
        self,
        game_id: str,
        *,
        specs: list[DocIngestTaskSpec],
    ) -> JobResponse:
        """Create a doc_ingest job and launch background parsing/chunking for accepted documents."""
        if not specs:
            raise BadRequestError("没有需要解析入库的文档", code="EMPTY_DOC_INGEST")
        safe_game_id, _game_record, ctx = await self._resolve_game_context(game_id)

        def _create_job(conn: sqlite3.Connection) -> JobResponse:
            now = utc_now_iso()
            job_id = str(uuid.uuid4())
            init_msg = f"已加入文档解析切片队列，共 {len(specs)} 篇文档"
            conn.execute(
                """
                INSERT INTO jobs (
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                ) VALUES (?, 'doc_ingest', 'queued', ?, 0, 0, ?, '', ?, ?)
                """,
                (job_id, len(specs), init_msg, now, now),
            )
            row = conn.execute(
                """
                SELECT
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                FROM jobs
                WHERE id = ?
                """,
                (job_id,),
            ).fetchone()
            assert row is not None
            return _row_to_job_response(row)

        job = await ctx.run_write(_create_job)
        running = _RunningJob(
            job_id=job.id,
            game_id=safe_game_id,
            job_type="doc_ingest",
            document_ids=[spec.document_id for spec in specs],
        )
        await self._register_running_job(running)
        running.task = asyncio.create_task(
            self._run_doc_ingest_job(
                running=running,
                ctx=ctx,
                specs=list(specs),
            ),
            name=f"doc-ingest-{safe_game_id[:8]}-{job.id[:8]}",
        )
        return job

    async def _run_doc_ingest_job(
        self,
        *,
        running: _RunningJob,
        ctx: GameContext,
        specs: list[DocIngestTaskSpec],
    ) -> None:
        job_id = running.job_id
        doc_ids = [spec.document_id for spec in specs]
        total = len(specs)
        total_chunks_created = 0
        total_chunks_indexed = 0
        vector_warnings: list[str] = []

        try:
            if running.cancel_event.is_set() or ctx.is_closed:
                await self._finalize_cancelled_doc_ingest_job(
                    ctx,
                    job_id=job_id,
                    doc_ids=doc_ids,
                )
                return

            await self._safe_run_write(
                ctx,
                lambda conn: conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'running',
                        message = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (f"正在解析文档并切片（0/{total}）", utc_now_iso(), job_id),
                ),
            )

            for spec in specs:
                if running.cancel_event.is_set() or ctx.is_closed:
                    await self._finalize_cancelled_doc_ingest_job(
                        ctx,
                        job_id=job_id,
                        doc_ids=doc_ids,
                    )
                    return

                # 1. Verify the document still exists and mark it indexing.
                def _mark_indexing(
                    conn: sqlite3.Connection,
                    *,
                    target_doc_id: str = spec.document_id,
                ) -> bool:
                    exists = conn.execute(
                        "SELECT 1 FROM documents WHERE id = ?",
                        (target_doc_id,),
                    ).fetchone()
                    if exists is None:
                        return False
                    conn.execute(
                        """
                        UPDATE documents
                        SET status = 'indexing', error_message = NULL, updated_at = ?
                        WHERE id = ?
                        """,
                        (utc_now_iso(), target_doc_id),
                    )
                    return True

                still_exists = await self._safe_run_write(ctx, _mark_indexing)
                if not still_exists:
                    # Document was deleted while queued; skip gracefully and count as done.
                    await self._safe_run_write(
                        ctx,
                        lambda conn, _id=spec.document_id: self._record_doc_ingest_success_sync(
                            conn,
                            job_id=job_id,
                            document_id=_id,
                            chunks=None,
                            skip_doc_write=True,
                        ),
                    )
                    continue

                # 2. Parse & chunk off the event loop (CPU-bound PDF/DOCX/JSON work).
                try:
                    raw_file_path = ctx.resolve_subpath("rawDocs", spec.raw_filename)
                    parsed, chunks = await asyncio.to_thread(
                        self._parse_and_chunk_sync,
                        raw_file_path,
                        spec,
                    )
                    # Cache normalized extracted Markdown for PDF/DOCX/JSON for instant preview.
                    if spec.source_format in ("pdf", "docx", "json"):
                        cache_path = ctx.resolve_subpath(
                            "rawDocs",
                            extracted_cache_filename(spec.document_id),
                        )
                        await asyncio.to_thread(
                            write_bytes_atomic,
                            cache_path,
                            parsed.normalized_text.encode("utf-8"),
                        )
                except asyncio.CancelledError:
                    raise
                except DocumentParseError as exc:
                    err_msg = exc.message
                    logger.warning(
                        "Document ingest failed for %s (%s) in game %s: %s",
                        spec.document_id,
                        spec.source_filename,
                        running.game_id,
                        err_msg,
                    )
                    await self._safe_run_write(
                        ctx,
                        lambda conn, _spec=spec, _err=err_msg: self._record_doc_ingest_failure_sync(
                            conn,
                            job_id=job_id,
                            document_id=_spec.document_id,
                            label=_spec.source_filename,
                            error_message=_err,
                            preserve_existing_chunks=_spec.is_reparse,
                        ),
                    )
                    continue
                except Exception as exc:
                    err_msg = f"文档解析失败：{exc}"
                    logger.exception(
                        "Unexpected error parsing document %s (%s) in game %s",
                        spec.document_id,
                        spec.source_filename,
                        running.game_id,
                    )
                    await self._safe_run_write(
                        ctx,
                        lambda conn, _spec=spec, _err=err_msg: self._record_doc_ingest_failure_sync(
                            conn,
                            job_id=job_id,
                            document_id=_spec.document_id,
                            label=_spec.source_filename,
                            error_message=_err,
                            preserve_existing_chunks=_spec.is_reparse,
                        ),
                    )
                    continue

                if running.cancel_event.is_set() or ctx.is_closed:
                    await self._finalize_cancelled_doc_ingest_job(
                        ctx,
                        job_id=job_id,
                        doc_ids=doc_ids,
                    )
                    return

                # 3. Persist chunks + jieba FTS5 rows atomically and mark document ready.
                total_chunks_created += len(chunks)
                created_chunk_ids = await self._safe_run_write(
                    ctx,
                    lambda conn, _id=spec.document_id, _chunks=chunks, _fm=parsed.frontmatter: (
                        self._record_doc_ingest_success_sync(
                            conn,
                            job_id=job_id,
                            document_id=_id,
                            chunks=_chunks,
                            frontmatter=_fm,
                            skip_doc_write=False,
                        )
                    ),
                )

                # 4. Sync chunks_vec with graceful non-silent degradation (never holds DB lock).
                if created_chunk_ids and not running.cancel_event.is_set() and not ctx.is_closed:
                    vec_res = await self._lore_vector_service.sync_chunks(
                        running.game_id,
                        created_chunk_ids,
                        strict=False,
                    )
                    total_chunks_indexed += vec_res.indexedCount
                    if vec_res.status == "unconfigured":
                        if "unconfigured" not in vector_warnings:
                            vector_warnings.append("unconfigured")
                    elif vec_res.status == "dim_mismatch":
                        if "dim_mismatch" not in vector_warnings:
                            vector_warnings.append("dim_mismatch")
                    elif vec_res.status == "error":
                        warn_text = vec_res.message or "部分切片语义向量写入失败"
                        vector_warnings.append(warn_text)

            if running.cancel_event.is_set() or ctx.is_closed:
                await self._finalize_cancelled_doc_ingest_job(
                    ctx,
                    job_id=job_id,
                    doc_ids=doc_ids,
                )
                return

            await self._finalize_doc_ingest_job(
                ctx,
                job_id=job_id,
                total_chunks_created=total_chunks_created,
                total_chunks_indexed=total_chunks_indexed,
                vector_warnings=vector_warnings,
            )
        except asyncio.CancelledError:
            running.cancel_event.set()
            await self._finalize_cancelled_doc_ingest_job(
                ctx,
                job_id=job_id,
                doc_ids=doc_ids,
            )
            return
        except Exception as exc:
            err_msg = f"文档解析任务异常中止：{exc}"
            logger.exception("Unexpected crash in doc_ingest job %s: %s", job_id, exc)
            await self._safe_run_write(
                ctx,
                lambda conn: self._mark_doc_ingest_unexpected_error_sync(
                    conn,
                    job_id=job_id,
                    doc_ids=doc_ids,
                    error_text=err_msg,
                ),
            )
        finally:
            await self._unregister_running_job(running)

    @staticmethod
    def _parse_and_chunk_sync(
        raw_file_path: Path,
        spec: DocIngestTaskSpec,
    ) -> tuple[ParsedDocument, list[ChunkDraft]]:
        parsed = parse_document_file(
            raw_file_path,
            source_format=spec.source_format,
            json_mapping=spec.json_mapping,
        )
        chunks = chunk_sections(
            parsed.sections,
            chunk_size=spec.chunk_size,
            chunk_overlap=spec.chunk_overlap,
            min_chunk_size=spec.min_chunk_size,
        )
        if not chunks:
            raise DocumentParseError(
                "文档切片结果为空，未提取到有效文本内容",
                code="EMPTY_DOCUMENT",
            )
        return parsed, chunks

    @staticmethod
    def _record_doc_ingest_success_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        document_id: str,
        chunks: list[ChunkDraft] | None,
        frontmatter: dict[str, Any] | None = None,
        skip_doc_write: bool,
    ) -> list[str]:
        now = utc_now_iso()
        created_chunk_ids: list[str] = []
        if not skip_doc_write and chunks is not None:
            doc_row = conn.execute(
                "SELECT title, folder_path FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if doc_row is not None:
                doc_title = str(doc_row["title"] or "")
                old_rows = conn.execute(
                    "SELECT id FROM chunks WHERE document_id = ?",
                    (document_id,),
                ).fetchall()
                old_chunk_ids = [str(r["id"]) for r in old_rows]
                if old_chunk_ids:
                    delete_chunk_fts_sync(conn, old_chunk_ids)
                    delete_chunk_vectors_sync(conn, old_chunk_ids)
                conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))

                # Resolve any gamelore://entity/<uuid> links strictly within this game's DB.
                per_chunk_candidate_entities: list[list[str]] = []
                all_candidate_entity_ids: set[str] = set()
                for draft in chunks:
                    refs = extract_gamelore_references(f"{draft.heading_path}\n{draft.content}")
                    per_chunk_candidate_entities.append(refs.entity_ids)
                    all_candidate_entity_ids.update(refs.entity_ids)

                valid_entity_ids: set[str] = set()
                if all_candidate_entity_ids:
                    cand_list = list(all_candidate_entity_ids)
                    placeholders = ", ".join("?" for _ in cand_list)
                    erows = conn.execute(
                        f"SELECT id FROM entities WHERE id IN ({placeholders})",
                        cand_list,
                    ).fetchall()
                    valid_entity_ids = {str(r["id"]) for r in erows}

                chunk_rows: list[tuple[Any, ...]] = []
                fts_entries: list[tuple[str, str, str, str]] = []
                for draft, cand_entities in zip(
                    chunks,
                    per_chunk_candidate_entities,
                    strict=True,
                ):
                    cid = str(uuid.uuid4())
                    created_chunk_ids.append(cid)
                    linked_ids = [eid for eid in cand_entities if eid in valid_entity_ids]
                    chunk_rows.append(
                        (
                            cid,
                            document_id,
                            draft.seq_index,
                            draft.heading_path,
                            draft.content,
                            draft.token_estimate,
                            json.dumps(linked_ids, ensure_ascii=False),
                            now,
                        )
                    )
                    fts_entries.append((cid, draft.heading_path, draft.content, doc_title))

                conn.executemany(
                    """
                    INSERT INTO chunks (
                        id, document_id, seq_index, heading_path, content,
                        token_estimate, linked_entity_ids_json, is_manual_edited,
                        embedding_status, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'pending', ?)
                    """,
                    chunk_rows,
                )
                bulk_insert_chunks_fts_sync(conn, fts_entries)

                # Backfill documents.folder_path from YAML frontmatter if currently empty.
                next_folder_path = str(doc_row["folder_path"] or "")
                if not next_folder_path and isinstance(frontmatter, dict):
                    for key in ("folderPath", "folder_path", "folder"):
                        raw_folder = frontmatter.get(key)
                        if isinstance(raw_folder, str) and raw_folder.strip():
                            try:
                                next_folder_path = normalize_folder_path(raw_folder)
                            except ValueError:
                                next_folder_path = ""
                            if next_folder_path:
                                break

                conn.execute(
                    """
                    UPDATE documents
                    SET status = 'ready',
                        chunk_count = ?,
                        folder_path = ?,
                        error_message = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (len(chunks), next_folder_path, now, document_id),
                )

        row = conn.execute(
            "SELECT total, done, failed FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return created_chunk_ids
        total = int(row["total"])
        new_done = int(row["done"]) + 1
        failed = int(row["failed"])
        processed = new_done + failed
        msg = (
            f"正在解析文档并建立索引（{processed}/{total}，失败 {failed}）"
            if failed > 0
            else f"正在解析文档并建立索引（{processed}/{total}）"
        )
        conn.execute(
            """
            UPDATE jobs
            SET done = ?, message = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_done, msg, now, job_id),
        )
        return created_chunk_ids

    @staticmethod
    def _record_doc_ingest_failure_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        document_id: str,
        label: str,
        error_message: str,
        preserve_existing_chunks: bool = False,
    ) -> None:
        now = utc_now_iso()
        if preserve_existing_chunks:
            conn.execute(
                """
                UPDATE documents
                SET status = 'error',
                    error_message = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (error_message[:1000], now, document_id),
            )
        else:
            conn.execute(
                """
                UPDATE documents
                SET status = 'error',
                    chunk_count = 0,
                    error_message = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (error_message[:1000], now, document_id),
            )
        row = conn.execute(
            "SELECT total, done, failed, error_log FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return
        total = int(row["total"])
        done = int(row["done"])
        new_failed = int(row["failed"]) + 1
        processed = done + new_failed
        next_log = _append_error_log(
            row["error_log"],
            {
                "documentId": document_id,
                "label": label,
                "error": error_message[:1000],
            },
        )
        msg = f"正在解析文档并建立索引（{processed}/{total}，失败 {new_failed}）"
        conn.execute(
            """
            UPDATE jobs
            SET failed = ?, message = ?, error_log = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_failed, msg, next_log, now, job_id),
        )

    async def _finalize_doc_ingest_job(
        self,
        ctx: GameContext,
        *,
        job_id: str,
        total_chunks_created: int,
        total_chunks_indexed: int,
        vector_warnings: list[str],
    ) -> None:
        def _finish(conn: sqlite3.Connection) -> None:
            row = conn.execute(
                "SELECT total, done, failed FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return
            total = int(row["total"])
            done = int(row["done"])
            failed = int(row["failed"])
            now = utc_now_iso()

            vec_suffix = ""
            if total_chunks_created > 0:
                if "dim_mismatch" in vector_warnings:
                    vec_suffix = (
                        "；已建立中文关键词索引，但向量维度与全局配置不一致，请点击「一键重建向量索引」"
                    )
                elif "unconfigured" in vector_warnings:
                    vec_suffix = (
                        "；已建立中文关键词索引（尚未配置 Embedding 模型，暂未生成语义向量）"
                    )
                elif vector_warnings:
                    vec_suffix = (
                        f"；已建立中文关键词索引，向量同步 {total_chunks_indexed}/"
                        f"{total_chunks_created} 条（部分失败，可点击重建索引补齐）"
                    )
                elif total_chunks_indexed == total_chunks_created:
                    vec_suffix = "，并完成中文分词与语义向量索引"

            if done == 0 and failed > 0:
                status: JobStatus = "error"
                msg = f"文档解析全部失败（0/{total} 成功，{failed} 篇失败，请展开查看错误原因）"
            elif failed > 0:
                status = "done"
                msg = (
                    f"文档解析完成：{done}/{total} 篇成功（共生成 {total_chunks_created} 条切片"
                    f"{vec_suffix}），{failed} 篇失败"
                )
            else:
                status = "done"
                msg = (
                    f"文档解析全部完成：{done}/{total} 篇就绪，共生成 {total_chunks_created} 条切片"
                    f"{vec_suffix}"
                )
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, message = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, msg, now, job_id),
            )

        await self._safe_run_write(ctx, _finish)
        if not ctx.is_closed:
            await ctx.checkpoint_wal()

    async def _finalize_cancelled_doc_ingest_job(
        self,
        ctx: GameContext,
        *,
        job_id: str,
        doc_ids: list[str],
    ) -> None:
        def _cleanup(conn: sqlite3.Connection) -> None:
            now = utc_now_iso()
            if doc_ids:
                placeholders = ", ".join("?" for _ in doc_ids)
                conn.execute(
                    f"""
                    UPDATE documents
                    SET status = 'error',
                        error_message = '导入任务已手动取消',
                        updated_at = ?
                    WHERE id IN ({placeholders})
                      AND status IN ('pending', 'indexing')
                    """,
                    [now, *doc_ids],
                )
            row = conn.execute(
                "SELECT total, done, failed FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return
            total = int(row["total"])
            done = int(row["done"])
            failed = int(row["failed"])
            msg = f"文档解析任务已取消（已完成 {done}/{total}，失败 {failed}）"
            conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled', message = ?, updated_at = ?
                WHERE id = ?
                """,
                (msg, now, job_id),
            )

        await self._safe_run_write(ctx, _cleanup)

    @staticmethod
    def _mark_doc_ingest_unexpected_error_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        doc_ids: list[str],
        error_text: str,
    ) -> None:
        now = utc_now_iso()
        if doc_ids:
            placeholders = ", ".join("?" for _ in doc_ids)
            conn.execute(
                f"""
                UPDATE documents
                SET status = 'error', error_message = ?, updated_at = ?
                WHERE id IN ({placeholders}) AND status IN ('pending', 'indexing')
                """,
                [error_text[:1000], now, *doc_ids],
            )
        conn.execute(
            """
            UPDATE jobs
            SET status = 'error', message = ?, updated_at = ?
            WHERE id = ?
            """,
            (error_text[:1000], now, job_id),
        )

    async def _finalize_cancelled_reindex_job(
        self,
        ctx: GameContext,
        *,
        job_id: str,
    ) -> None:
        await self._safe_run_write(
            ctx,
            lambda conn: conn.execute(
                """
                UPDATE jobs
                SET status = 'cancelled',
                    message = '向量索引重建任务已取消',
                    updated_at = ?
                WHERE id = ?
                """,
                (utc_now_iso(), job_id),
            ),
        )
