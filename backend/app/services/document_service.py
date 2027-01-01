"""Per-game knowledge document storage, listing, preview, metadata update, and deletion."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import UploadFile

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.sqlite_utils import utc_now_iso
from app.errors import AppError, BadRequestError, ConflictError, NotFoundError
from app.schemas.assets import VectorSyncResponse
from app.schemas.documents import (
    DOCUMENT_CATEGORIES,
    DOCUMENT_STATUSES,
    ChunkCreateRequest,
    ChunkDeleteResponse,
    ChunkItemResponse,
    ChunkListResponse,
    ChunkMutationResponse,
    ChunkUpdateRequest,
    DocumentCategory,
    DocumentDetailResponse,
    DocumentItemResponse,
    DocumentListResponse,
    DocumentReparseRequest,
    DocumentReparseResponse,
    DocumentStatus,
    DocumentUpdateRequest,
    DocumentUploadItemResult,
    DocumentUploadManifestItem,
    DocumentUploadResponse,
    JsonMappingInput,
)
from app.schemas.entities import UUID_LOWER_RE
from app.schemas.games import DeleteResultResponse
from app.services.chunking import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_MIN_CHUNK_SIZE,
    estimate_tokens,
    validate_chunk_params,
)
from app.services.document_parser import (
    EXTENSION_TO_FORMAT,
    FORMAT_TO_MEDIA_TYPE,
    FORMAT_TO_STORAGE_EXT,
    DocumentFormat,
    DocumentParseError,
    decode_text_bytes,
    detect_document_format,
    extracted_cache_filename,
    parse_document_file,
)
from app.services.folder_utils import (
    build_folder_filter_sql,
    build_folder_tree,
    collect_folder_counts,
    normalize_folder_path,
)
from app.services.image_processing import write_bytes_atomic
from app.services.lore_vector_service import (
    LoreVectorService,
    delete_chunk_fts_sync,
    delete_chunk_vectors_sync,
    read_chunk_vector_coverage_sync,
    upsert_chunk_fts_sync,
)
from app.services.reference_protocol import build_ref_uri, extract_gamelore_references
from app.services.settings_service import SettingsService
from app.workers.job_manager import DocIngestTaskSpec, JobManager

logger = logging.getLogger("gamelorehub.document_service")

UPLOAD_READ_CHUNK_BYTES = 64 * 1024
MAX_UPLOAD_FILES_PER_BATCH = 100
MAX_PREVIEW_CHARS = 500_000

_OS_DRIVE_OR_UNC_RE = re.compile(r"^(?:[A-Za-z]:/|//)")
_BRACKET_PAIRS: dict[str, str] = {
    "(": ")",
    "（": "）",
    "[": "]",
    "【": "】",
    "《": "》",
    "「": "」",
    "『": "』",
    "{": "}",
}
_CLOSING_TO_OPENING: dict[str, str] = {v: k for k, v in _BRACKET_PAIRS.items()}
_DOCUMENT_SEARCH_SCOPE: list[str] = ["title", "sourceFilename", "folderPath"]
_DOCUMENT_SEARCH_HINT = (
    "GET /documents?q= 仅筛选文档标题、文件名与目录路径；"
    "如需检索正文切片或语义问答，请使用 POST /api/v1/games/{gameId}/search（mode=\"lore\"）"
)


def validate_document_id(doc_id: str) -> str:
    """Validate canonical lowercase UUID format for a docId."""
    if not isinstance(doc_id, str) or not UUID_LOWER_RE.fullmatch(doc_id):
        raise BadRequestError(
            "非法的 docId 格式，必须为标准小写 UUID",
            code="INVALID_DOCUMENT_ID",
            details={"docId": doc_id},
        )
    return doc_id


def validate_chunk_id(chunk_id: str) -> str:
    """Validate canonical lowercase UUID format for a chunkId."""
    if not isinstance(chunk_id, str) or not UUID_LOWER_RE.fullmatch(chunk_id):
        raise BadRequestError(
            "非法的 chunkId 格式，必须为标准小写 UUID",
            code="INVALID_CHUNK_ID",
            details={"chunkId": chunk_id},
        )
    return chunk_id


def _build_document_raw_url(game_id: str, doc_id: str) -> str:
    return f"/api/v1/games/{game_id}/documents/{doc_id}/raw"


def _split_unbracketed_slashes(text: str) -> list[str]:
    """Split on '/' only when not inside paired brackets such as '角色（邀约/后日谈）.md'."""
    parts: list[str] = []
    stack: list[str] = []
    current: list[str] = []
    for ch in text:
        if ch in _BRACKET_PAIRS:
            stack.append(_BRACKET_PAIRS[ch])
            current.append(ch)
        elif ch in _CLOSING_TO_OPENING:
            if stack and stack[-1] == ch:
                stack.pop()
            current.append(ch)
        elif ch == "/" and not stack:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


def _sanitize_original_filename(raw_name: str | None) -> str:
    """Sanitize client filename while preserving inline '/' titles without silent truncation.

    Strips OS absolute/drive/UNC prefixes and traversal segments ('..', '.'), while keeping
    relative names containing '/' (e.g. '阿贝多（邀约/后日谈）.md' or '邀约/后日谈.md') intact.
    Disk files are always stored under immutable rawDocs/<docUuid>.<ext>.
    """
    if not raw_name:
        return "untitled.txt"

    cleaned = raw_name.replace("\x00", "").replace("\\", "/").strip()
    if not cleaned:
        return "untitled.txt"

    has_os_prefix = bool(_OS_DRIVE_OR_UNC_RE.match(cleaned)) or cleaned.startswith("/")
    segments = [seg.strip() for seg in _split_unbracketed_slashes(cleaned)]
    has_traversal = any(seg in (".", "..") for seg in segments if seg)

    if has_os_prefix or has_traversal:
        safe_segments = [
            seg
            for seg in segments
            if seg and seg not in (".", "..") and not re.fullmatch(r"[A-Za-z]:", seg)
        ]
        if safe_segments:
            return safe_segments[-1][:255]
        return "untitled.txt"

    normalized = "/".join(seg for seg in segments if seg)
    return normalized[:255] if normalized else "untitled.txt"


def _extract_folder_and_filename(
    raw_name: str | None,
    *,
    extract_folder_from_path: bool = False,
) -> tuple[str, str]:
    """Return `(derived_folder_path, sanitized_filename)` for an uploaded document."""
    sanitized = _sanitize_original_filename(raw_name)
    if not extract_folder_from_path:
        return "", sanitized

    parts = [seg.strip() for seg in _split_unbracketed_slashes(sanitized) if seg.strip()]
    if len(parts) <= 1:
        return "", sanitized

    try:
        folder = normalize_folder_path("/".join(parts[:-1]))
    except ValueError:
        folder = ""
    return folder, parts[-1][:255]


def _derive_document_title(filename: str) -> str:
    """Derive document title by stripping only the trailing extension (never splitting on '/')."""
    cleaned = filename.strip()
    if not cleaned:
        return "未命名文档"

    lowered = cleaned.lower()
    for ext in sorted(EXTENSION_TO_FORMAT.keys(), key=len, reverse=True):
        if lowered.endswith(ext) and len(cleaned) > len(ext):
            stem = cleaned[: -len(ext)].strip()
            if stem:
                return stem[:255]

    dot_idx = cleaned.rfind(".")
    slash_idx = cleaned.rfind("/")
    if dot_idx > slash_idx + 1:
        stem = cleaned[:dot_idx].strip()
        if stem:
            return stem[:255]
    return cleaned[:255] or "未命名文档"


def _extract_raw_storage_filename(raw_path: str) -> str:
    cleaned = raw_path.strip().replace("\\", "/")
    if cleaned.startswith("rawDocs/"):
        return cleaned.split("/", 1)[1]
    return cleaned


def _parse_json_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item.strip()]


def _safe_file_size(ctx: GameContext, raw_path: str) -> int:
    storage_name = _extract_raw_storage_filename(raw_path)
    if not storage_name:
        return 0
    try:
        path = ctx.resolve_subpath("rawDocs", storage_name)
        return path.stat().st_size if path.is_file() else 0
    except (AppError, OSError):
        return 0


def _truncate_preview(text: str) -> tuple[str, bool, int]:
    total_len = len(text)
    if total_len <= MAX_PREVIEW_CHARS:
        return text, False, total_len
    return text[:MAX_PREVIEW_CHARS], True, total_len


@dataclass(frozen=True, slots=True)
class RawDocumentTarget:
    """Resolved on-disk file metadata for streaming an uploaded raw document."""

    path: Path
    media_type: str
    source_filename: str


class DocumentService:
    """Per-game knowledge document service enforcing physical isolation and async ingest."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        settings_service: SettingsService,
        lore_vector_service: LoreVectorService,
        job_manager: JobManager,
        max_document_size_bytes: int = 50 * 1024 * 1024,
        max_upload_files_per_batch: int = MAX_UPLOAD_FILES_PER_BATCH,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._settings_service = settings_service
        self._lore_vector_service = lore_vector_service
        self._job_manager = job_manager
        self._max_document_size_bytes = max_document_size_bytes
        self._max_upload_files_per_batch = max_upload_files_per_batch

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

    async def _read_upload_bytes(self, upload: UploadFile) -> bytes:
        chunks: list[bytes] = []
        total = 0
        limit = self._max_document_size_bytes
        while True:
            piece = await upload.read(UPLOAD_READ_CHUNK_BYTES)
            if not piece:
                break
            total += len(piece)
            if total > limit:
                max_mb = max(1, limit // (1024 * 1024))
                raise BadRequestError(
                    f"文档大小超过限制（最大支持 {max_mb} MB）",
                    code="FILE_TOO_LARGE",
                    details={"maxSizeBytes": limit},
                )
            chunks.append(piece)
        return b"".join(chunks)

    @staticmethod
    def _row_to_document_item(
        ctx: GameContext,
        row: sqlite3.Row,
        *,
        game_id: str,
        file_size: int | None = None,
    ) -> DocumentItemResponse:
        doc_id = str(row["id"])
        raw_path = str(row["raw_path"] or "")
        size = file_size if file_size is not None else _safe_file_size(ctx, raw_path)
        return DocumentItemResponse(
            id=doc_id,
            title=str(row["title"]),
            category=row["category"],
            sourceFilename=str(row["source_filename"]),
            sourceFormat=row["source_format"],
            rawPath=raw_path,
            folderPath=str(row["folder_path"] or ""),
            contentSha256=str(row["content_sha256"] or ""),
            refUri=build_ref_uri("document", doc_id),
            fileSize=size,
            chunkCount=int(row["chunk_count"]),
            manualEditedCount=int(row["manual_edited_count"]),
            status=row["status"],
            errorMessage=str(row["error_message"]) if row["error_message"] is not None else None,
            rawUrl=_build_document_raw_url(game_id, doc_id),
            createdAt=str(row["created_at"]),
            updatedAt=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_chunk_item(row: sqlite3.Row) -> ChunkItemResponse:
        content = str(row["content"])
        return ChunkItemResponse(
            id=str(row["id"]),
            documentId=str(row["document_id"]),
            seqIndex=int(row["seq_index"]),
            headingPath=str(row["heading_path"] or ""),
            content=content,
            charCount=len(content),
            tokenEstimate=int(row["token_estimate"]),
            linkedEntityIds=_parse_json_str_list(row["linked_entity_ids_json"]),
            referencedAssetIds=extract_gamelore_references(content).asset_ids,
            isManualEdited=bool(row["is_manual_edited"]),
            embeddingStatus=row["embedding_status"],
            updatedAt=str(row["updated_at"]),
        )

    async def upload_documents(
        self,
        game_id: str,
        *,
        files: list[UploadFile],
        category: DocumentCategory = "worldview",
        folder_path: str = "",
        extract_folder_from_path: bool = False,
        manifest: (
            list[DocumentUploadManifestItem]
            | dict[str, DocumentUploadManifestItem]
            | None
        ) = None,
        json_mapping: JsonMappingInput | None = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
        min_chunk_size: int = DEFAULT_MIN_CHUNK_SIZE,
    ) -> DocumentUploadResponse:
        """Validate files, dedupe by SHA-256, backup rawDocs, and start doc_ingest."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        if not files:
            raise BadRequestError("请至少上传一个文档文件", code="NO_FILES_UPLOADED")
        if len(files) > self._max_upload_files_per_batch:
            raise BadRequestError(
                f"单次批量上传最多支持 {self._max_upload_files_per_batch} 个文档文件",
                code="TOO_MANY_FILES",
                details={
                    "maxFiles": self._max_upload_files_per_batch,
                    "receivedFiles": len(files),
                },
            )
        if category not in DOCUMENT_CATEGORIES:
            raise BadRequestError(f"不支持的文档分类：{category}", code="INVALID_CATEGORY")

        try:
            base_folder = normalize_folder_path(folder_path)
        except ValueError as exc:
            raise BadRequestError(str(exc), code="INVALID_FOLDER_PATH") from exc

        if isinstance(manifest, list) and len(manifest) != len(files):
            raise BadRequestError(
                f"manifest 数组长度（{len(manifest)}）必须与上传文件数（{len(files)}）一致",
                code="INVALID_MANIFEST",
            )

        valid_chunk_size, valid_chunk_overlap = validate_chunk_params(chunk_size, chunk_overlap)
        valid_min_chunk_size = max(0, min(int(min_chunk_size), valid_chunk_size // 2))
        parser_mapping = json_mapping.to_parser_mapping() if json_mapping is not None else None

        @dataclass(slots=True)
        class _PreparedFile:
            doc_id: str
            title: str
            category: DocumentCategory
            folder_path: str
            source_filename: str
            source_format: DocumentFormat
            content_sha256: str
            storage_name: str
            raw_path: str
            raw_bytes: bytes
            file_size: int
            target_path: Path
            result_index: int

        results: list[DocumentUploadItemResult] = []
        prepared: list[_PreparedFile] = []

        for file_idx, upload in enumerate(files):
            raw_upload_name = upload.filename
            derived_folder, original_name = _extract_folder_and_filename(
                raw_upload_name,
                extract_folder_from_path=extract_folder_from_path,
            )
            manifest_item: DocumentUploadManifestItem | None = None
            if isinstance(manifest, list):
                manifest_item = manifest[file_idx]
            elif isinstance(manifest, dict):
                manifest_item = (
                    manifest.get(raw_upload_name or "")
                    or manifest.get(original_name)
                )

            item_category: DocumentCategory = (
                manifest_item.category if manifest_item and manifest_item.category else category
            )
            if manifest_item and manifest_item.folderPath is not None:
                item_folder = manifest_item.folderPath
            elif derived_folder and base_folder:
                item_folder = normalize_folder_path(f"{base_folder}/{derived_folder}")
            elif derived_folder:
                item_folder = derived_folder
            else:
                item_folder = base_folder

            item_title = (
                manifest_item.title
                if manifest_item and manifest_item.title
                else _derive_document_title(original_name)
            )

            try:
                source_format = detect_document_format(original_name)
                raw_bytes = await self._read_upload_bytes(upload)
                if not raw_bytes:
                    raise DocumentParseError("上传的文档文件为空", code="EMPTY_DOCUMENT")

                content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
                doc_id = str(uuid.uuid4())
                storage_ext = FORMAT_TO_STORAGE_EXT[source_format]
                storage_name = f"{doc_id}.{storage_ext}"
                raw_path = f"rawDocs/{storage_name}"
                target_path = ctx.resolve_subpath("rawDocs", storage_name)

                result_index = len(results)
                results.append(
                    DocumentUploadItemResult(
                        filename=original_name,
                        status="queued",
                        duplicate=False,
                        documentId=doc_id,
                        sourceFormat=source_format,
                        message="已接收，等待后台解析切片",
                    )
                )
                prepared.append(
                    _PreparedFile(
                        doc_id=doc_id,
                        title=item_title,
                        category=item_category,
                        folder_path=item_folder,
                        source_filename=original_name,
                        source_format=source_format,
                        content_sha256=content_sha256,
                        storage_name=storage_name,
                        raw_path=raw_path,
                        raw_bytes=raw_bytes,
                        file_size=len(raw_bytes),
                        target_path=target_path,
                        result_index=result_index,
                    )
                )
            except AppError as exc:
                results.append(
                    DocumentUploadItemResult(
                        filename=original_name,
                        status="failed",
                        duplicate=False,
                        message=exc.message,
                        errorCode=exc.code,
                    )
                )
            except Exception as exc:
                logger.exception("Unexpected error reading upload %s", original_name)
                results.append(
                    DocumentUploadItemResult(
                        filename=original_name,
                        status="failed",
                        duplicate=False,
                        message=f"文件读取或保存失败：{exc}",
                        errorCode="UPLOAD_WRITE_ERROR",
                    )
                )
            finally:
                try:
                    await upload.close()
                except Exception:
                    pass

        if not prepared:
            return DocumentUploadResponse(
                items=results,
                totalCount=len(results),
                queuedCount=0,
                duplicateCount=0,
                failedCount=len(results),
                jobId=None,
                job=None,
            )

        now = utc_now_iso()
        written_paths: list[Path] = []

        def _insert_with_dedupe(
            conn: sqlite3.Connection,
        ) -> tuple[
            list[_PreparedFile],
            dict[str, DocumentItemResponse],
            dict[int, DocumentItemResponse],
        ]:
            hashes = list(dict.fromkeys(item.content_sha256 for item in prepared))
            existing_by_sha: dict[str, DocumentItemResponse] = {}
            if hashes:
                placeholders = ", ".join("?" for _ in hashes)
                existing_rows = conn.execute(
                    f"""
                    SELECT
                        d.id, d.title, d.category, d.source_filename, d.source_format,
                        d.raw_path, d.folder_path, d.content_sha256, d.chunk_count,
                        d.status, d.error_message, d.created_at, d.updated_at,
                        COALESCE((
                            SELECT SUM(c.is_manual_edited)
                            FROM chunks c
                            WHERE c.document_id = d.id
                        ), 0) AS manual_edited_count
                    FROM documents d
                    WHERE d.content_sha256 IN ({placeholders})
                      AND d.status != 'error'
                    ORDER BY d.created_at ASC, d.id ASC
                    """,
                    hashes,
                ).fetchall()
                for row in existing_rows:
                    sha = str(row["content_sha256"])
                    if sha and sha not in existing_by_sha:
                        existing_by_sha[sha] = self._row_to_document_item(
                            ctx, row, game_id=safe_game_id
                        )

            accepted_items: list[_PreparedFile] = []
            inserted_docs: dict[str, DocumentItemResponse] = {}
            duplicate_docs_by_idx: dict[int, DocumentItemResponse] = {}

            for item in prepared:
                dup_doc = existing_by_sha.get(item.content_sha256)
                if dup_doc is not None:
                    duplicate_docs_by_idx[item.result_index] = dup_doc
                    continue

                write_bytes_atomic(item.target_path, item.raw_bytes)
                written_paths.append(item.target_path)

                conn.execute(
                    """
                    INSERT INTO documents (
                        id, title, category, source_filename, source_format,
                        raw_path, folder_path, content_sha256, chunk_count,
                        status, error_message, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'pending', NULL, ?, ?)
                    """,
                    (
                        item.doc_id,
                        item.title,
                        item.category,
                        item.source_filename,
                        item.source_format,
                        item.raw_path,
                        item.folder_path,
                        item.content_sha256,
                        now,
                        now,
                    ),
                )
                doc_resp = DocumentItemResponse(
                    id=item.doc_id,
                    title=item.title,
                    category=item.category,
                    sourceFilename=item.source_filename,
                    sourceFormat=item.source_format,
                    rawPath=item.raw_path,
                    folderPath=item.folder_path,
                    contentSha256=item.content_sha256,
                    refUri=build_ref_uri("document", item.doc_id),
                    fileSize=item.file_size,
                    chunkCount=0,
                    manualEditedCount=0,
                    status="pending",
                    errorMessage=None,
                    rawUrl=_build_document_raw_url(safe_game_id, item.doc_id),
                    createdAt=now,
                    updatedAt=now,
                )
                existing_by_sha[item.content_sha256] = doc_resp
                inserted_docs[item.doc_id] = doc_resp
                accepted_items.append(item)

            return accepted_items, inserted_docs, duplicate_docs_by_idx

        try:
            accepted, inserted_map, dup_map = await ctx.run_write(_insert_with_dedupe)
        except Exception:
            for path in written_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

        for result_idx, dup_doc in dup_map.items():
            results[result_idx] = DocumentUploadItemResult(
                filename=results[result_idx].filename,
                status="duplicate",
                duplicate=True,
                documentId=dup_doc.id,
                sourceFormat=dup_doc.sourceFormat,
                message=f"已存在相同内容文档「{dup_doc.title}」，已跳过重复入库",
                document=dup_doc,
            )

        for item in accepted:
            results[item.result_index].document = inserted_map[item.doc_id]

        duplicate_count = len(dup_map)
        queued_count = len(accepted)
        failed_count = len(results) - queued_count - duplicate_count

        if not accepted:
            return DocumentUploadResponse(
                items=results,
                totalCount=len(results),
                queuedCount=0,
                duplicateCount=duplicate_count,
                failedCount=failed_count,
                jobId=None,
                job=None,
            )

        specs = [
            DocIngestTaskSpec(
                document_id=item.doc_id,
                title=item.title,
                source_filename=item.source_filename,
                source_format=item.source_format,
                raw_filename=item.storage_name,
                json_mapping=parser_mapping if item.source_format == "json" else None,
                chunk_size=valid_chunk_size,
                chunk_overlap=valid_chunk_overlap,
                min_chunk_size=valid_min_chunk_size,
            )
            for item in accepted
        ]
        job = await self._job_manager.enqueue_doc_ingest(safe_game_id, specs=specs)

        return DocumentUploadResponse(
            items=results,
            totalCount=len(results),
            queuedCount=queued_count,
            duplicateCount=duplicate_count,
            failedCount=failed_count,
            jobId=job.id,
            job=job,
        )

    async def list_documents(
        self,
        game_id: str,
        *,
        category: DocumentCategory | None = None,
        status: DocumentStatus | None = None,
        q: str | None = None,
        folder_path: str | None = None,
        recursive: bool = True,
        page: int = 1,
        page_size: int = 50,
    ) -> DocumentListResponse:
        """List documents in a single game with pagination, folder tree, counts & coverage."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        raw_models = await self._settings_service.get_raw_models_config()
        global_dim = raw_models.embedding.dimensions
        global_model = raw_models.embedding.model.strip() or None
        global_protocol = raw_models.embedding.protocol if global_model else None
        cleaned_q = q.strip() if q else ""
        normalized_folder: str | None = None
        if folder_path is not None:
            try:
                normalized_folder = normalize_folder_path(folder_path)
            except ValueError as exc:
                raise BadRequestError(str(exc), code="INVALID_FOLDER_PATH") from exc

        def _query(conn: sqlite3.Connection) -> DocumentListResponse:
            category_counts: dict[DocumentCategory, int] = {c: 0 for c in DOCUMENT_CATEGORIES}
            for row in conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM documents GROUP BY category"
            ).fetchall():
                cat = row["category"]
                if cat in category_counts:
                    category_counts[cat] = int(row["cnt"])

            status_counts: dict[DocumentStatus, int] = {s: 0 for s in DOCUMENT_STATUSES}
            for row in conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM documents GROUP BY status"
            ).fetchall():
                st = row["status"]
                if st in status_counts:
                    status_counts[st] = int(row["cnt"])

            folder_rows = conn.execute(
                "SELECT folder_path, COUNT(*) AS cnt FROM documents GROUP BY folder_path"
            ).fetchall()
            folder_counts = collect_folder_counts(
                (str(r["folder_path"] or ""), int(r["cnt"])) for r in folder_rows
            )
            folders = build_folder_tree(folder_counts)

            total_all = sum(category_counts.values())
            coverage = read_chunk_vector_coverage_sync(
                conn,
                global_dim=global_dim,
                global_model=global_model,
                global_protocol=global_protocol,
            )

            clauses: list[str] = []
            params: list[Any] = []
            if category is not None:
                clauses.append("d.category = ?")
                params.append(category)
            if status is not None:
                clauses.append("d.status = ?")
                params.append(status)
            if normalized_folder is not None:
                f_sql, f_params = build_folder_filter_sql(
                    "d.folder_path",
                    normalized_folder,
                    recursive=recursive,
                )
                clauses.append(f_sql)
                params.extend(f_params)
            if cleaned_q:
                like = f"%{cleaned_q}%"
                clauses.append(
                    "(d.title LIKE ? OR d.source_filename LIKE ? OR d.folder_path LIKE ?)"
                )
                params.extend([like, like, like])

            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            filtered_total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM documents d {where_sql}",
                    params,
                ).fetchone()[0]
            )

            offset = (page - 1) * page_size
            rows = conn.execute(
                f"""
                SELECT
                    d.id, d.title, d.category, d.source_filename, d.source_format,
                    d.raw_path, d.folder_path, d.content_sha256, d.chunk_count,
                    d.status, d.error_message, d.created_at, d.updated_at,
                    COALESCE(cm.manual_edited_count, 0) AS manual_edited_count
                FROM documents d
                LEFT JOIN (
                    SELECT document_id, SUM(is_manual_edited) AS manual_edited_count
                    FROM chunks
                    GROUP BY document_id
                ) cm ON cm.document_id = d.id
                {where_sql}
                ORDER BY d.created_at DESC, d.id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            ).fetchall()

            items = [
                self._row_to_document_item(ctx, r, game_id=safe_game_id) for r in rows
            ]
            search_hint = _DOCUMENT_SEARCH_HINT if cleaned_q else None
            return DocumentListResponse(
                items=items,
                total=filtered_total,
                totalAll=total_all,
                page=page,
                pageSize=page_size,
                categoryCounts=category_counts,
                statusCounts=status_counts,
                folderCounts=folder_counts,
                folders=folders,
                searchScope=list(_DOCUMENT_SEARCH_SCOPE),
                searchHint=search_hint,
                indexedChunkCount=coverage.indexed_chunk_count,
                totalChunkCount=coverage.total_chunk_count,
                pendingChunkCount=coverage.pending_chunk_count,
                errorChunkCount=coverage.error_chunk_count,
                indexStatus=coverage.index_status,
                embeddingModel=coverage.embedding_model,
                embeddingDim=coverage.embedding_dim,
                globalEmbeddingDim=coverage.global_embedding_dim,
            )

        return await ctx.run_read(_query)

    async def get_document(self, game_id: str, doc_id: str) -> DocumentDetailResponse:
        """Fetch document metadata, readable original/extracted text preview, and heading list."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_doc_id = validate_document_id(doc_id)

        def _fetch(conn: sqlite3.Connection) -> tuple[DocumentItemResponse, list[str]]:
            row = conn.execute(
                """
                SELECT
                    d.id, d.title, d.category, d.source_filename, d.source_format,
                    d.raw_path, d.folder_path, d.content_sha256, d.chunk_count,
                    d.status, d.error_message, d.created_at, d.updated_at,
                    COALESCE((
                        SELECT SUM(c.is_manual_edited)
                        FROM chunks c
                        WHERE c.document_id = d.id
                    ), 0) AS manual_edited_count
                FROM documents d
                WHERE d.id = ?
                """,
                (safe_doc_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到文档：{safe_doc_id}",
                    code="DOCUMENT_NOT_FOUND",
                    details={"gameId": safe_game_id, "docId": safe_doc_id},
                )
            heading_rows = conn.execute(
                """
                SELECT heading_path
                FROM chunks
                WHERE document_id = ? AND TRIM(heading_path) != ''
                ORDER BY seq_index ASC
                """,
                (safe_doc_id,),
            ).fetchall()
            headings: list[str] = []
            seen: set[str] = set()
            for hr in heading_rows:
                hp = str(hr["heading_path"])
                if hp not in seen:
                    seen.add(hp)
                    headings.append(hp)
            return self._row_to_document_item(ctx, row, game_id=safe_game_id), headings

        item, heading_paths = await ctx.run_read(_fetch)
        original_text, raw_json_text, truncated, total_len = await asyncio.to_thread(
            self._load_document_preview_sync,
            ctx,
            item,
        )

        return DocumentDetailResponse(
            **item.model_dump(),
            originalText=original_text,
            rawJsonText=raw_json_text,
            originalTextTruncated=truncated,
            originalTextTotalLength=total_len,
            headingPaths=heading_paths,
        )

    @staticmethod
    def _load_document_preview_sync(
        ctx: GameContext,
        item: DocumentItemResponse,
    ) -> tuple[str, str | None, bool, int]:
        storage_name = _extract_raw_storage_filename(item.rawPath)
        raw_file = ctx.resolve_subpath("rawDocs", storage_name) if storage_name else None
        cache_file = ctx.resolve_subpath("rawDocs", extracted_cache_filename(item.id))

        raw_json_text: str | None = None
        full_text = ""

        if item.sourceFormat in ("md", "txt"):
            if raw_file is not None and raw_file.is_file():
                try:
                    full_text = decode_text_bytes(
                        raw_file.read_bytes(),
                        format_label=item.sourceFormat.upper(),
                    )
                except DocumentParseError:
                    full_text = ""
        elif item.sourceFormat == "json":
            if cache_file.is_file():
                try:
                    full_text = cache_file.read_text(encoding="utf-8")
                except OSError:
                    full_text = ""
            if raw_file is not None and raw_file.is_file():
                try:
                    decoded_raw = decode_text_bytes(raw_file.read_bytes(), format_label="JSON")
                    try:
                        parsed_obj = json.loads(decoded_raw)
                        pretty = json.dumps(parsed_obj, ensure_ascii=False, indent=2)
                    except json.JSONDecodeError:
                        pretty = decoded_raw
                    raw_json_text = pretty[:MAX_PREVIEW_CHARS]
                except (DocumentParseError, OSError):
                    raw_json_text = None
        else:
            # pdf / docx: prefer cached extracted Markdown produced during doc_ingest.
            if cache_file.is_file():
                try:
                    full_text = cache_file.read_text(encoding="utf-8")
                except OSError:
                    full_text = ""
            elif item.status == "ready" and raw_file is not None and raw_file.is_file():
                # Graceful fallback if cache file was manually deleted.
                try:
                    parsed = parse_document_file(raw_file, source_format=item.sourceFormat)
                    full_text = parsed.normalized_text
                    write_bytes_atomic(cache_file, full_text.encode("utf-8"))
                except Exception:
                    full_text = ""

        preview, truncated, total_len = _truncate_preview(full_text)
        return preview, raw_json_text, truncated, total_len

    async def update_document(
        self,
        game_id: str,
        doc_id: str,
        payload: DocumentUpdateRequest,
    ) -> DocumentDetailResponse:
        """Update a document's title and/or category."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_doc_id = validate_document_id(doc_id)

        def _update(conn: sqlite3.Connection) -> None:
            row = conn.execute(
                "SELECT id, title, category, folder_path FROM documents WHERE id = ?",
                (safe_doc_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到文档：{safe_doc_id}",
                    code="DOCUMENT_NOT_FOUND",
                    details={"gameId": safe_game_id, "docId": safe_doc_id},
                )
            next_title = payload.title if payload.title is not None else str(row["title"])
            next_category = payload.category if payload.category is not None else row["category"]
            next_folder = (
                payload.folderPath
                if payload.folderPath is not None
                else str(row["folder_path"] or "")
            )
            conn.execute(
                """
                UPDATE documents
                SET title = ?, category = ?, folder_path = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_title, next_category, next_folder, utc_now_iso(), safe_doc_id),
            )

        await ctx.run_write(_update)
        return await self.get_document(safe_game_id, safe_doc_id)

    async def delete_document(self, game_id: str, doc_id: str) -> DeleteResultResponse:
        """Delete a document, cascade its chunks & index rows, and remove rawDocs files."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_doc_id = validate_document_id(doc_id)

        def _delete(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT raw_path FROM documents WHERE id = ?",
                (safe_doc_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到文档：{safe_doc_id}",
                    code="DOCUMENT_NOT_FOUND",
                    details={"gameId": safe_game_id, "docId": safe_doc_id},
                )
            raw_path = str(row["raw_path"] or "")

            chunk_rows = conn.execute(
                "SELECT id FROM chunks WHERE document_id = ?",
                (safe_doc_id,),
            ).fetchall()
            chunk_ids = [str(r["id"]) for r in chunk_rows]
            if chunk_ids:
                placeholders = ", ".join("?" for _ in chunk_ids)
                conn.execute(
                    f"DELETE FROM chunks_fts WHERE chunk_id IN ({placeholders})",
                    chunk_ids,
                )
                has_vec = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chunks_vec'"
                ).fetchone()
                if has_vec is not None:
                    conn.execute(
                        f"DELETE FROM chunks_vec WHERE chunk_id IN ({placeholders})",
                        chunk_ids,
                    )

            conn.execute("DELETE FROM documents WHERE id = ?", (safe_doc_id,))
            return raw_path

        raw_path = await ctx.run_write(_delete)

        def _cleanup_files() -> None:
            storage_name = _extract_raw_storage_filename(raw_path)
            if storage_name:
                try:
                    ctx.resolve_subpath("rawDocs", storage_name).unlink(missing_ok=True)
                except (AppError, OSError) as exc:
                    logger.warning("Failed to remove raw document %s: %s", storage_name, exc)
            try:
                ctx.resolve_subpath("rawDocs", extracted_cache_filename(safe_doc_id)).unlink(
                    missing_ok=True
                )
            except (AppError, OSError) as exc:
                logger.warning("Failed to remove extracted cache for %s: %s", safe_doc_id, exc)

        await asyncio.to_thread(_cleanup_files)
        return DeleteResultResponse(deleted=True, id=safe_doc_id)

    async def resolve_raw_document_file(self, game_id: str, doc_id: str) -> RawDocumentTarget:
        """Resolve and verify the on-disk raw backup file for downloading."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_doc_id = validate_document_id(doc_id)

        def _lookup(conn: sqlite3.Connection) -> tuple[str, DocumentFormat, str]:
            row = conn.execute(
                "SELECT raw_path, source_format, source_filename FROM documents WHERE id = ?",
                (safe_doc_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到文档：{safe_doc_id}",
                    code="DOCUMENT_NOT_FOUND",
                    details={"gameId": safe_game_id, "docId": safe_doc_id},
                )
            return str(row["raw_path"] or ""), row["source_format"], str(row["source_filename"])

        raw_path, source_format, source_filename = await ctx.run_read(_lookup)
        storage_name = _extract_raw_storage_filename(raw_path)
        if not storage_name:
            raise NotFoundError("原始文档文件缺失", code="RAW_DOCUMENT_MISSING")

        file_path = ctx.resolve_subpath("rawDocs", storage_name)
        if not file_path.is_file():
            raise NotFoundError(
                "原始文档文件在磁盘上不存在",
                code="RAW_DOCUMENT_MISSING",
                details={"docId": safe_doc_id},
            )
        media_type = FORMAT_TO_MEDIA_TYPE.get(source_format, "application/octet-stream")
        return RawDocumentTarget(
            path=file_path,
            media_type=media_type,
            source_filename=source_filename or storage_name,
        )

    async def list_document_chunks(
        self,
        game_id: str,
        doc_id: str,
        *,
        q: str | None = None,
        heading_path: str | None = None,
        page: int = 1,
        page_size: int = 30,
    ) -> ChunkListResponse:
        """Return paginated chunks for a single document with optional keyword/heading filters."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_doc_id = validate_document_id(doc_id)
        cleaned_q = q.strip() if q else ""
        cleaned_heading = heading_path.strip() if heading_path else ""

        def _query(conn: sqlite3.Connection) -> ChunkListResponse:
            doc_exists = conn.execute(
                "SELECT 1 FROM documents WHERE id = ?",
                (safe_doc_id,),
            ).fetchone()
            if doc_exists is None:
                raise NotFoundError(
                    f"未找到文档：{safe_doc_id}",
                    code="DOCUMENT_NOT_FOUND",
                    details={"gameId": safe_game_id, "docId": safe_doc_id},
                )

            stats_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_all,
                    COALESCE(SUM(is_manual_edited), 0) AS manual_edited_count
                FROM chunks
                WHERE document_id = ?
                """,
                (safe_doc_id,),
            ).fetchone()
            total_all = int(stats_row["total_all"]) if stats_row is not None else 0
            manual_edited_count = (
                int(stats_row["manual_edited_count"]) if stats_row is not None else 0
            )

            heading_rows = conn.execute(
                """
                SELECT heading_path
                FROM chunks
                WHERE document_id = ? AND TRIM(heading_path) != ''
                ORDER BY seq_index ASC
                """,
                (safe_doc_id,),
            ).fetchall()
            available_headings: list[str] = []
            seen_headings: set[str] = set()
            for hr in heading_rows:
                hp = str(hr["heading_path"])
                if hp not in seen_headings:
                    seen_headings.add(hp)
                    available_headings.append(hp)

            clauses = ["document_id = ?"]
            params: list[Any] = [safe_doc_id]
            if cleaned_heading:
                clauses.append("heading_path = ?")
                params.append(cleaned_heading)
            if cleaned_q:
                like = f"%{cleaned_q}%"
                clauses.append("(content LIKE ? OR heading_path LIKE ?)")
                params.extend([like, like])

            where_sql = " AND ".join(clauses)
            filtered_total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM chunks WHERE {where_sql}",
                    params,
                ).fetchone()[0]
            )

            offset = (page - 1) * page_size
            rows = conn.execute(
                f"""
                SELECT
                    id, document_id, seq_index, heading_path, content,
                    token_estimate, linked_entity_ids_json, is_manual_edited,
                    embedding_status, updated_at
                FROM chunks
                WHERE {where_sql}
                ORDER BY seq_index ASC, id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            ).fetchall()

            return ChunkListResponse(
                documentId=safe_doc_id,
                items=[self._row_to_chunk_item(r) for r in rows],
                total=filtered_total,
                page=page,
                pageSize=page_size,
                totalAll=total_all,
                manualEditedCount=manual_edited_count,
                availableHeadingPaths=available_headings,
            )

        return await ctx.run_read(_query)

    async def reparse_document(
        self,
        game_id: str,
        doc_id: str,
        payload: DocumentReparseRequest,
    ) -> DocumentReparseResponse:
        """Reparse a document from rawDocs with strict manual-edit overwrite protection (409)."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_doc_id = validate_document_id(doc_id)
        valid_chunk_size, valid_chunk_overlap = validate_chunk_params(
            payload.chunkSize,
            payload.chunkOverlap,
        )
        parser_mapping = (
            payload.jsonMapping.to_parser_mapping() if payload.jsonMapping is not None else None
        )

        if await self._job_manager.is_document_ingesting(safe_game_id, safe_doc_id):
            raise ConflictError(
                "该文档正在后台解析中，请等待当前解析任务完成后再重试",
                code="DOCUMENT_REPARSE_IN_PROGRESS",
                details={"gameId": safe_game_id, "documentId": safe_doc_id},
            )

        def _check_and_prepare(
            conn: sqlite3.Connection,
        ) -> tuple[str, str, DocumentFormat, str, int]:
            row = conn.execute(
                """
                SELECT title, source_filename, source_format, raw_path, content_sha256
                FROM documents
                WHERE id = ?
                """,
                (safe_doc_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到文档：{safe_doc_id}",
                    code="DOCUMENT_NOT_FOUND",
                    details={"gameId": safe_game_id, "docId": safe_doc_id},
                )

            manual_count = int(
                conn.execute(
                    """
                    SELECT COALESCE(SUM(is_manual_edited), 0)
                    FROM chunks
                    WHERE document_id = ?
                    """,
                    (safe_doc_id,),
                ).fetchone()[0]
            )
            if manual_count > 0 and not payload.overwriteManual:
                raise ConflictError(
                    f"该文档包含 {manual_count} 条手工精修切片，默认受保护。"
                    "如需覆盖重建，请显式勾选「覆盖手工精修切片」后重试",
                    code="MANUAL_EDITED_CHUNKS_EXIST",
                    details={
                        "documentId": safe_doc_id,
                        "manualEditedCount": manual_count,
                    },
                )

            raw_path = str(row["raw_path"] or "")
            storage_name = _extract_raw_storage_filename(raw_path)
            if not storage_name:
                raise NotFoundError(
                    "原始文档备份缺失，无法重新解析",
                    code="RAW_DOCUMENT_MISSING",
                    details={"documentId": safe_doc_id},
                )
            raw_file = ctx.resolve_subpath("rawDocs", storage_name)
            if not raw_file.is_file():
                raise NotFoundError(
                    "原始文档备份文件在磁盘上不存在，无法重新解析",
                    code="RAW_DOCUMENT_MISSING",
                    details={"documentId": safe_doc_id},
                )

            existing_sha = str(row["content_sha256"] or "").strip()
            next_sha = existing_sha or hashlib.sha256(raw_file.read_bytes()).hexdigest()

            conn.execute(
                """
                UPDATE documents
                SET status = 'pending',
                    content_sha256 = ?,
                    error_message = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (next_sha, utc_now_iso(), safe_doc_id),
            )
            return (
                str(row["title"]),
                str(row["source_filename"]),
                row["source_format"],
                storage_name,
                manual_count,
            )

        (
            title,
            source_filename,
            source_format,
            storage_name,
            manual_count,
        ) = await ctx.run_write(_check_and_prepare)

        spec = DocIngestTaskSpec(
            document_id=safe_doc_id,
            title=title,
            source_filename=source_filename,
            source_format=source_format,
            raw_filename=storage_name,
            json_mapping=parser_mapping if source_format == "json" else None,
            chunk_size=valid_chunk_size,
            chunk_overlap=valid_chunk_overlap,
            min_chunk_size=max(0, min(payload.minChunkSize, valid_chunk_size // 2)),
            is_reparse=True,
        )
        job = await self._job_manager.enqueue_doc_ingest(safe_game_id, specs=[spec])
        return DocumentReparseResponse(
            documentId=safe_doc_id,
            jobId=job.id,
            job=job,
            overwroteManualCount=manual_count if payload.overwriteManual else 0,
        )

    @staticmethod
    def _verify_entities_exist_sync(
        conn: sqlite3.Connection,
        *,
        game_id: str,
        entity_ids: list[str],
    ) -> None:
        if not entity_ids:
            return
        placeholders = ", ".join("?" for _ in entity_ids)
        rows = conn.execute(
            f"SELECT id FROM entities WHERE id IN ({placeholders})",
            entity_ids,
        ).fetchall()
        found = {str(r["id"]) for r in rows}
        missing = [eid for eid in entity_ids if eid not in found]
        if missing:
            raise NotFoundError(
                f"当前游戏中未找到指定的关联实体：{', '.join(missing[:5])}",
                code="ENTITY_NOT_FOUND",
                details={"gameId": game_id, "missingEntityIds": missing},
            )

    @staticmethod
    def _resequence_document_chunks_sync(
        conn: sqlite3.Connection,
        document_id: str,
    ) -> tuple[int, int]:
        rows = conn.execute(
            """
            SELECT id, seq_index, is_manual_edited
            FROM chunks
            WHERE document_id = ?
            ORDER BY seq_index ASC, id ASC
            """,
            (document_id,),
        ).fetchall()
        manual_count = 0
        for expected_idx, row in enumerate(rows):
            if int(row["is_manual_edited"]):
                manual_count += 1
            if int(row["seq_index"]) != expected_idx:
                conn.execute(
                    "UPDATE chunks SET seq_index = ? WHERE id = ?",
                    (expected_idx, str(row["id"])),
                )
        total_count = len(rows)
        conn.execute(
            """
            UPDATE documents
            SET chunk_count = ?, updated_at = ?
            WHERE id = ?
            """,
            (total_count, utc_now_iso(), document_id),
        )
        return total_count, manual_count

    async def create_chunk(
        self,
        game_id: str,
        doc_id: str,
        payload: ChunkCreateRequest,
    ) -> ChunkMutationResponse:
        """Manually insert a chunk (at end or after afterChunkId) and sync FTS5 + vector."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_doc_id = validate_document_id(doc_id)
        new_chunk_id = str(uuid.uuid4())
        token_est = estimate_tokens(payload.content)
        now = utc_now_iso()

        def _insert(conn: sqlite3.Connection) -> None:
            doc_row = conn.execute(
                "SELECT id, title FROM documents WHERE id = ?",
                (safe_doc_id,),
            ).fetchone()
            if doc_row is None:
                raise NotFoundError(
                    f"未找到文档：{safe_doc_id}",
                    code="DOCUMENT_NOT_FOUND",
                    details={"gameId": safe_game_id, "docId": safe_doc_id},
                )
            doc_title = str(doc_row["title"] or "")

            self._verify_entities_exist_sync(
                conn,
                game_id=safe_game_id,
                entity_ids=payload.linkedEntityIds,
            )

            if payload.afterChunkId is not None:
                anchor = conn.execute(
                    """
                    SELECT seq_index
                    FROM chunks
                    WHERE id = ? AND document_id = ?
                    """,
                    (payload.afterChunkId, safe_doc_id),
                ).fetchone()
                if anchor is None:
                    raise NotFoundError(
                        f"未找到同文档内的目标前驱切片：{payload.afterChunkId}",
                        code="CHUNK_NOT_FOUND",
                        details={
                            "gameId": safe_game_id,
                            "documentId": safe_doc_id,
                            "afterChunkId": payload.afterChunkId,
                        },
                    )
                insert_seq = int(anchor["seq_index"]) + 1
                conn.execute(
                    """
                    UPDATE chunks
                    SET seq_index = seq_index + 1
                    WHERE document_id = ? AND seq_index >= ?
                    """,
                    (safe_doc_id, insert_seq),
                )
            else:
                max_row = conn.execute(
                    """
                    SELECT COALESCE(MAX(seq_index), -1) AS max_seq
                    FROM chunks
                    WHERE document_id = ?
                    """,
                    (safe_doc_id,),
                ).fetchone()
                insert_seq = int(max_row["max_seq"]) + 1 if max_row is not None else 0

            conn.execute(
                """
                INSERT INTO chunks (
                    id, document_id, seq_index, heading_path, content,
                    token_estimate, linked_entity_ids_json, is_manual_edited,
                    embedding_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'pending', ?)
                """,
                (
                    new_chunk_id,
                    safe_doc_id,
                    insert_seq,
                    payload.headingPath,
                    payload.content,
                    token_est,
                    json.dumps(payload.linkedEntityIds, ensure_ascii=False),
                    now,
                ),
            )
            upsert_chunk_fts_sync(
                conn,
                chunk_id=new_chunk_id,
                heading_path=payload.headingPath,
                content=payload.content,
                document_title=doc_title,
            )
            self._resequence_document_chunks_sync(conn, safe_doc_id)

        await ctx.run_write(_insert)

        vector_sync = await self._lore_vector_service.sync_chunks(
            safe_game_id,
            [new_chunk_id],
            strict=False,
        )

        def _read_created(conn: sqlite3.Connection) -> ChunkItemResponse:
            row = conn.execute(
                """
                SELECT
                    id, document_id, seq_index, heading_path, content,
                    token_estimate, linked_entity_ids_json, is_manual_edited,
                    embedding_status, updated_at
                FROM chunks
                WHERE id = ?
                """,
                (new_chunk_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_chunk_item(row)

        item = await ctx.run_read(_read_created)
        return ChunkMutationResponse(**item.model_dump(), vectorSync=vector_sync)

    async def update_chunk(
        self,
        game_id: str,
        chunk_id: str,
        payload: ChunkUpdateRequest,
    ) -> ChunkMutationResponse:
        """Edit a single chunk; mark is_manual_edited=1 only when headingPath or content changes."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_chunk_id = validate_chunk_id(chunk_id)

        def _update(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                """
                SELECT
                    id, document_id, heading_path, content,
                    linked_entity_ids_json, is_manual_edited, embedding_status
                FROM chunks
                WHERE id = ?
                """,
                (safe_chunk_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到切片：{safe_chunk_id}",
                    code="CHUNK_NOT_FOUND",
                    details={"gameId": safe_game_id, "chunkId": safe_chunk_id},
                )

            old_heading = str(row["heading_path"] or "")
            old_content = str(row["content"] or "")
            old_linked = _parse_json_str_list(row["linked_entity_ids_json"])
            old_manual = int(row["is_manual_edited"])
            old_emb_status = str(row["embedding_status"])
            doc_id = str(row["document_id"])

            next_heading = (
                payload.headingPath if payload.headingPath is not None else old_heading
            )
            next_content = payload.content if payload.content is not None else old_content
            next_linked = (
                payload.linkedEntityIds if payload.linkedEntityIds is not None else old_linked
            )

            if payload.linkedEntityIds is not None:
                self._verify_entities_exist_sync(
                    conn,
                    game_id=safe_game_id,
                    entity_ids=next_linked,
                )

            text_changed = (next_heading != old_heading) or (next_content != old_content)
            text_fields_supplied = bool({"headingPath", "content"} & payload.model_fields_set)
            next_manual = 1 if text_changed else old_manual
            needs_vector_sync = text_changed or (text_fields_supplied and old_emb_status != "ready")
            next_emb_status = "pending" if needs_vector_sync else old_emb_status
            now = utc_now_iso()

            conn.execute(
                """
                UPDATE chunks
                SET heading_path = ?,
                    content = ?,
                    token_estimate = ?,
                    linked_entity_ids_json = ?,
                    is_manual_edited = ?,
                    embedding_status = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    next_heading,
                    next_content,
                    estimate_tokens(next_content),
                    json.dumps(next_linked, ensure_ascii=False),
                    next_manual,
                    next_emb_status,
                    now,
                    safe_chunk_id,
                ),
            )
            if text_changed:
                d_row = conn.execute(
                    "SELECT title FROM documents WHERE id = ?",
                    (doc_id,),
                ).fetchone()
                doc_title = str(d_row["title"] or "") if d_row is not None else ""
                upsert_chunk_fts_sync(
                    conn,
                    chunk_id=safe_chunk_id,
                    heading_path=next_heading,
                    content=next_content,
                    document_title=doc_title,
                )
            conn.execute(
                "UPDATE documents SET updated_at = ? WHERE id = ?",
                (now, doc_id),
            )
            return needs_vector_sync

        needs_vector_sync = await ctx.run_write(_update)

        if needs_vector_sync:
            vector_sync = await self._lore_vector_service.sync_chunks(
                safe_game_id,
                [safe_chunk_id],
                strict=False,
            )
        else:
            vector_sync = VectorSyncResponse(
                status="skipped",
                message="切片文本未变更，已有向量索引保持有效",
                indexedCount=0,
                skippedCount=1,
            )

        def _read_updated(conn: sqlite3.Connection) -> ChunkItemResponse:
            row = conn.execute(
                """
                SELECT
                    id, document_id, seq_index, heading_path, content,
                    token_estimate, linked_entity_ids_json, is_manual_edited,
                    embedding_status, updated_at
                FROM chunks
                WHERE id = ?
                """,
                (safe_chunk_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_chunk_item(row)

        item = await ctx.run_read(_read_updated)
        return ChunkMutationResponse(**item.model_dump(), vectorSync=vector_sync)

    async def delete_chunk(
        self,
        game_id: str,
        chunk_id: str,
    ) -> ChunkDeleteResponse:
        """Delete a single chunk, clean chunks_fts + chunks_vec, and compact seq_index."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        safe_chunk_id = validate_chunk_id(chunk_id)

        def _delete(conn: sqlite3.Connection) -> tuple[str, int, int]:
            row = conn.execute(
                "SELECT document_id FROM chunks WHERE id = ?",
                (safe_chunk_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到切片：{safe_chunk_id}",
                    code="CHUNK_NOT_FOUND",
                    details={"gameId": safe_game_id, "chunkId": safe_chunk_id},
                )
            doc_id = str(row["document_id"])
            delete_chunk_fts_sync(conn, [safe_chunk_id])
            delete_chunk_vectors_sync(conn, [safe_chunk_id])
            conn.execute("DELETE FROM chunks WHERE id = ?", (safe_chunk_id,))
            total_count, manual_count = self._resequence_document_chunks_sync(conn, doc_id)
            return doc_id, total_count, manual_count

        doc_id, chunk_count, manual_count = await ctx.run_write(_delete)
        return ChunkDeleteResponse(
            deleted=True,
            id=safe_chunk_id,
            documentId=doc_id,
            chunkCount=chunk_count,
            manualEditedCount=manual_count,
        )
