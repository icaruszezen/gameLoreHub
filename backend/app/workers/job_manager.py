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
from app.services.asset_vector_service import (
    EMBEDDING_BATCH_SIZE,
    AssetVectorInput,
    AssetVectorService,
    load_asset_vector_inputs_sync,
    upsert_asset_vectors_sync,
)
from app.services.chunking import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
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
from app.services.image_processing import prepare_image_for_vlm, write_bytes_atomic
from app.services.model_client import ModelClientService, VlmEntityHint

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
    """Single uploaded document queued for background parsing and chunking."""

    document_id: str
    title: str
    source_filename: str
    source_format: DocumentFormat
    raw_filename: str
    json_mapping: JsonFieldMapping | None = None
    chunk_size: int = DEFAULT_CHUNK_SIZE
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP


@dataclass(slots=True)
class _RunningJob:
    """In-memory handle tracking an active asyncio background job for a game."""

    job_id: str
    game_id: str
    job_type: JobType
    asset_ids: list[str] = field(default_factory=list)
    document_ids: list[str] = field(default_factory=list)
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
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._model_client = model_client
        self._vector_service = vector_service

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
        ) -> tuple[JobResponse | None, list[str], int, int, list[str]]:
            if payload.assetIds is not None:
                target_ids = payload.assetIds
                placeholders = ", ".join("?" for _ in target_ids)
                rows = conn.execute(
                    f"""
                    SELECT id, vlm_status
                    FROM assets
                    WHERE id IN ({placeholders})
                    """,
                    target_ids,
                ).fetchall()
                status_map = {str(r["id"]): str(r["vlm_status"]) for r in rows}
                missing_ids = [aid for aid in target_ids if aid not in status_map]

                queued_ids: list[str] = []
                skipped_done = 0
                skipped_in_progress = 0
                for aid in target_ids:
                    st = status_map.get(aid)
                    if st is None:
                        continue
                    if st in ("queued", "running"):
                        skipped_in_progress += 1
                        continue
                    if payload.onlyFailed and st != "error":
                        if st == "done":
                            skipped_done += 1
                        continue
                    if st == "done" and not payload.force:
                        skipped_done += 1
                        continue
                    queued_ids.append(aid)
            else:
                # onlyFailed=True without explicit assetIds -> retry all failed assets in the game.
                rows = conn.execute(
                    """
                    SELECT id
                    FROM assets
                    WHERE vlm_status = 'error'
                    ORDER BY updated_at DESC, id ASC
                    """
                ).fetchall()
                queued_ids = [str(r["id"]) for r in rows]
                missing_ids = []
                skipped_done = 0
                skipped_in_progress = 0

            if not queued_ids:
                return None, [], skipped_done, skipped_in_progress, missing_ids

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
                skipped_in_progress,
                missing_ids,
            )

        (
            job,
            queued_ids,
            skipped_done,
            skipped_in_progress,
            missing_ids,
        ) = await ctx.run_write(_prepare)

        if job is None or not queued_ids:
            parts: list[str] = []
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
                skippedInProgressCount=skipped_in_progress,
                missingAssetIds=missing_ids,
                message=summary,
            )

        running = _RunningJob(
            job_id=job.id,
            game_id=safe_game_id,
            job_type="vlm_batch",
            asset_ids=queued_ids,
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

        msg = f"已启动批量语义打标任务，共 {len(queued_ids)} 张素材"
        if skipped_done > 0:
            msg += f"（已跳过 {skipped_done} 张已打标素材）"
        return VlmBatchResponse(
            jobId=job.id,
            job=job,
            queuedCount=len(queued_ids),
            queuedAssetIds=queued_ids,
            skippedDoneCount=skipped_done,
            skippedInProgressCount=skipped_in_progress,
            missingAssetIds=missing_ids,
            message=msg,
        )

    async def enqueue_rebuild_vectors(self, game_id: str) -> ReindexResponse:
        """Start a background rebuild_vectors job to recreate assets_vec (and chunks_vec)."""
        safe_game_id, _game_record, ctx = await self._resolve_game_context(game_id)
        await self._model_client.get_embedding_config()

        async with self._lock:
            existing = self._active_jobs.get(safe_game_id, {})
            if any(j.job_type == "rebuild_vectors" for j in existing.values()):
                raise ConflictError(
                    "当前游戏已有正在执行的向量索引重建任务，请等待完成",
                    code="REINDEX_ALREADY_RUNNING",
                    details={"gameId": safe_game_id},
                )

        def _create_job(conn: sqlite3.Connection) -> tuple[JobResponse, list[AssetVectorInput]]:
            all_inputs = load_asset_vector_inputs_sync(conn, asset_ids=None)
            indexable = [item for item in all_inputs if item.text]
            now = utc_now_iso()
            job_id = str(uuid.uuid4())
            init_msg = (
                f"准备重建视觉素材向量索引，共 {len(indexable)} 张可索引素材"
                if indexable
                else "准备重新初始化向量索引表结构"
            )
            conn.execute(
                """
                INSERT INTO jobs (
                    id, type, status, total, done, failed,
                    message, error_log, created_at, updated_at
                ) VALUES (?, 'rebuild_vectors', 'queued', ?, 0, 0, ?, '', ?, ?)
                """,
                (job_id, len(indexable), init_msg, now, now),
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
            return _row_to_job_response(row), indexable

        job, indexable_inputs = await ctx.run_write(_create_job)

        running = _RunningJob(
            job_id=job.id,
            game_id=safe_game_id,
            job_type="rebuild_vectors",
            asset_ids=[item.asset_id for item in indexable_inputs],
        )
        await self._register_running_job(running)
        running.task = asyncio.create_task(
            self._run_rebuild_vectors_job(
                running=running,
                ctx=ctx,
                indexable_inputs=indexable_inputs,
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
            def _save_caption(conn: sqlite3.Connection) -> bool:
                row = conn.execute(
                    "SELECT tags_json FROM assets WHERE id = ?",
                    (asset_id,),
                ).fetchone()
                if row is None:
                    return False
                existing_tags = _parse_json_str_list(row["tags_json"])
                merged_tags = _merge_vlm_tags(existing_tags, vlm_result.suggested_tags)
                now = utc_now_iso()
                conn.execute(
                    """
                    UPDATE assets
                    SET vlm_caption = ?, tags_json = ?, updated_at = ?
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
        indexable_inputs: list[AssetVectorInput],
    ) -> None:
        job_id = running.job_id
        total = len(indexable_inputs)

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
                        f"正在重建视觉素材向量索引（0/{total}）"
                        if total > 0
                        else "正在校验维度并重新初始化向量表",
                        utc_now_iso(),
                        job_id,
                    ),
                ),
            )

            emb_cfg = await self._model_client.get_embedding_config()

            if total == 0:
                if emb_cfg.dimensions is not None:
                    target_dim = emb_cfg.dimensions
                    target_model = emb_cfg.model
                else:
                    _, probe_meta = await self._model_client.embed_text("GameLoreHub reindex probe")
                    target_dim = probe_meta.dimension
                    target_model = probe_meta.model

                await self._safe_run_write(
                    ctx,
                    lambda conn: self._recreate_and_finish_empty_reindex_sync(
                        conn,
                        job_id=job_id,
                        embedding_dim=target_dim,
                        embedding_model=target_model,
                    ),
                )
                return

            recreated = False
            target_dim: int | None = None
            target_model = emb_cfg.model
            done_count = 0
            failed_count = 0

            for start in range(0, total, EMBEDDING_BATCH_SIZE):
                if running.cancel_event.is_set() or ctx.is_closed:
                    await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
                    return

                batch = indexable_inputs[start : start + EMBEDDING_BATCH_SIZE]
                batch_vectors: dict[str, list[float]] = {}
                batch_errors: list[dict[str, Any]] = []

                try:
                    batch_res = await self._model_client.embed_texts([item.text for item in batch])
                    actual_dim = batch_res.dimension
                    target_model = batch_res.model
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
                    for item, vec in zip(batch, batch_res.vectors, strict=True):
                        batch_vectors[item.asset_id] = vec
                except ConflictError:
                    raise
                except AppError as batch_err:
                    # Fall back per item so one bad asset does not abort the whole rebuild.
                    logger.warning(
                        "Batch embedding failed during reindex %s, falling back per item: %s",
                        job_id,
                        batch_err.message,
                    )
                    for item in batch:
                        if running.cancel_event.is_set() or ctx.is_closed:
                            await self._finalize_cancelled_reindex_job(ctx, job_id=job_id)
                            return
                        try:
                            vec, meta = await self._model_client.embed_text(item.text)
                            if (
                                emb_cfg.dimensions is not None
                                and meta.dimension != emb_cfg.dimensions
                            ):
                                raise ConflictError(
                                    f"全局 Embedding 配置维度为 {emb_cfg.dimensions}，"
                                    f"但模型实测输出为 {meta.dimension} 维",
                                    code="EMBEDDING_DIM_MISMATCH",
                                )
                            if target_dim is None:
                                target_dim = meta.dimension
                                target_model = meta.model
                            elif meta.dimension != target_dim:
                                raise ConflictError(
                                    f"重建过程中 Embedding 返回维度不一致"
                                    f"（{target_dim} vs {meta.dimension}）",
                                    code="EMBEDDING_DIM_MISMATCH",
                                )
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

                def _apply_batch(
                    conn: sqlite3.Connection,
                    *,
                    cur_vectors: dict[str, list[float]] = batch_vectors,
                    cur_errors: list[dict[str, Any]] = batch_errors,
                    cur_dim: int | None = target_dim,
                    cur_model: str = target_model,
                    prev_done: int = done_count,
                    prev_failed: int = failed_count,
                ) -> tuple[int, int]:
                    nonlocal recreated
                    now = utc_now_iso()
                    written = 0
                    if cur_vectors and cur_dim is not None:
                        if not recreated:
                            recreate_vector_tables_sync(
                                conn,
                                embedding_dim=cur_dim,
                                embedding_model=cur_model,
                            )
                            recreated = True
                        written = upsert_asset_vectors_sync(
                            conn,
                            vectors_by_asset_id=cur_vectors,
                            delete_ids=[],
                            embedding_dim=cur_dim,
                            embedding_model=cur_model,
                        )
                        # Heal assets whose VLM caption succeeded and only vectorization failed.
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
                    row = conn.execute(
                        "SELECT error_log FROM jobs WHERE id = ?",
                        (job_id,),
                    ).fetchone()
                    err_log = row["error_log"] if row is not None else ""
                    for err_entry in cur_errors:
                        err_log = _append_error_log(err_log, err_entry)
                    processed = cur_done + cur_failed
                    msg = (
                        f"正在重建视觉素材向量索引（{processed}/{total}，失败 {cur_failed}）"
                        if cur_failed > 0
                        else f"正在重建视觉素材向量索引（{processed}/{total}）"
                    )
                    conn.execute(
                        """
                        UPDATE jobs
                        SET done = ?, failed = ?, message = ?, error_log = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (cur_done, cur_failed, msg, err_log, now, job_id),
                    )
                    return cur_done, cur_failed

                updated = await self._safe_run_write(ctx, _apply_batch)
                if updated is None:
                    return
                done_count, failed_count = updated

            # Finalize rebuild job status.
            def _finish_reindex(conn: sqlite3.Connection) -> None:
                now = utc_now_iso()
                if done_count == 0 and failed_count > 0:
                    status: JobStatus = "error"
                    msg = f"向量索引重建失败（0/{total} 成功，{failed_count} 张失败）"
                elif failed_count > 0:
                    status = "done"
                    msg = (
                        f"向量索引重建完成（{target_dim} 维）："
                        f"{done_count}/{total} 张成功，{failed_count} 张失败"
                    )
                else:
                    status = "done"
                    msg = f"向量索引重建完成，已写入 {done_count} 张素材向量（{target_dim} 维）"
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, msg, now, job_id),
                )

            await self._safe_run_write(ctx, _finish_reindex)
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
    ) -> None:
        now = utc_now_iso()
        recreate_vector_tables_sync(
            conn,
            embedding_dim=embedding_dim,
            embedding_model=embedding_model,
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

                # 3. Persist chunks and mark document ready.
                total_chunks_created += len(chunks)
                await self._safe_run_write(
                    ctx,
                    lambda conn, _id=spec.document_id, _chunks=chunks: (
                        self._record_doc_ingest_success_sync(
                            conn,
                            job_id=job_id,
                            document_id=_id,
                            chunks=_chunks,
                            skip_doc_write=False,
                        )
                    ),
                )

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
        skip_doc_write: bool,
    ) -> None:
        now = utc_now_iso()
        if not skip_doc_write and chunks is not None:
            doc_exists = conn.execute(
                "SELECT 1 FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if doc_exists is not None:
                conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
                conn.executemany(
                    """
                    INSERT INTO chunks (
                        id, document_id, seq_index, heading_path, content,
                        token_estimate, linked_entity_ids_json, is_manual_edited,
                        embedding_status, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '[]', 0, 'pending', ?)
                    """,
                    [
                        (
                            str(uuid.uuid4()),
                            document_id,
                            draft.seq_index,
                            draft.heading_path,
                            draft.content,
                            draft.token_estimate,
                            now,
                        )
                        for draft in chunks
                    ],
                )
                conn.execute(
                    """
                    UPDATE documents
                    SET status = 'ready',
                        chunk_count = ?,
                        error_message = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (len(chunks), now, document_id),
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
            f"正在解析文档并切片（{processed}/{total}，失败 {failed}）"
            if failed > 0
            else f"正在解析文档并切片（{processed}/{total}）"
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
    def _record_doc_ingest_failure_sync(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        document_id: str,
        label: str,
        error_message: str,
    ) -> None:
        now = utc_now_iso()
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
        msg = f"正在解析文档并切片（{processed}/{total}，失败 {new_failed}）"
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
            if done == 0 and failed > 0:
                status: JobStatus = "error"
                msg = f"文档解析全部失败（0/{total} 成功，{failed} 篇失败，请展开查看错误原因）"
            elif failed > 0:
                status = "done"
                msg = (
                    f"文档解析完成：{done}/{total} 篇成功（共生成 {total_chunks_created} 条切片），"
                    f"{failed} 篇失败"
                )
            else:
                status = "done"
                msg = (
                    f"文档解析全部完成：{done}/{total} 篇就绪，共生成 {total_chunks_created} 条切片"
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
