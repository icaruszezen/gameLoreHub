"""Per-game visual assets (DAM) service with SHA-256 deduplication and multi-entity bindings."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from pydantic import ValidationError

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.sqlite_utils import utc_now_iso
from app.errors import AppError, BadRequestError, NotFoundError
from app.schemas.assets import (
    VLM_STATUSES,
    AssetBatchDeleteRequest,
    AssetBatchDeleteResponse,
    AssetBatchEntitiesRequest,
    AssetBatchEntitiesResponse,
    AssetBatchTagsRequest,
    AssetBatchTagsResponse,
    AssetDetailResponse,
    AssetEntitiesPutRequest,
    AssetEntityBindingInput,
    AssetEntityBindingResponse,
    AssetItemResponse,
    AssetListResponse,
    AssetUpdateRequest,
    AssetUploadItemResult,
    AssetUploadManifestItem,
    AssetUploadResponse,
    VectorSyncResponse,
    normalize_tags,
)
from app.schemas.entities import (
    UUID_LOWER_RE,
    AssetRole,
    EntitySummaryResponse,
    VlmCaptionSource,
    VlmStatus,
)
from app.schemas.games import DeleteResultResponse
from app.schemas.jobs import JobResponse, VlmBatchRequest
from app.schemas.settings import EmbeddingProtocol
from app.services.asset_vector_service import (
    AssetVectorService,
    delete_asset_vectors_sync,
    read_asset_vector_coverage_sync,
)
from app.services.entity_service import validate_entity_id
from app.services.image_processing import (
    ProcessedImage,
    multimodal_cache_filename,
    process_image_bytes,
    write_bytes_atomic,
)
from app.services.model_client import ModelNotConfiguredError
from app.services.reference_protocol import build_ref_uri
from app.services.settings_service import SettingsService
from app.workers.job_manager import JobManager

logger = logging.getLogger("gamelorehub.asset_service")

UPLOAD_READ_CHUNK_BYTES = 64 * 1024
UNASSIGNED_ENTITY_FILTER = "unassigned"


def validate_asset_id(asset_id: str) -> str:
    """Validate canonical lowercase UUID format for an assetId."""
    if not isinstance(asset_id, str) or not UUID_LOWER_RE.fullmatch(asset_id):
        raise BadRequestError(
            "非法的 assetId 格式，必须为标准小写 UUID",
            code="INVALID_ASSET_ID",
            details={"assetId": asset_id},
        )
    return asset_id


def _build_asset_thumb_url(game_id: str, asset_id: str) -> str:
    return f"/api/v1/games/{game_id}/assets/{asset_id}/thumb"


def _build_asset_file_url(game_id: str, asset_id: str) -> str:
    return f"/api/v1/games/{game_id}/assets/{asset_id}/file"


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item.strip()]


def _sanitize_original_filename(raw_name: str | None, fallback_ext: str) -> str:
    if raw_name:
        # Strip any client-supplied directory prefix while preserving Unicode basenames.
        basename = raw_name.replace("\\", "/").rsplit("/", 1)[-1].strip()
        basename = basename.replace("\x00", "")
        if basename:
            return basename[:255]
    return f"image.{fallback_ext}"


def _parse_asset_upload_manifest(
    raw_manifest: str | None,
) -> tuple[list[AssetUploadManifestItem] | None, dict[str, AssetUploadManifestItem] | None]:
    """Parse optional per-file manifest JSON for POST /assets/upload.

    Accepts:
    - JSON array aligned by index or `filename`: `[{...}, ...]`
    - JSON object wrapper: `{"items": [{...}, ...]}`
    - JSON map keyed by filename/basename: `{"a.png": {...}, ...}`
    """
    if raw_manifest is None:
        return None, None
    cleaned = raw_manifest.strip()
    if not cleaned:
        return None, None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise BadRequestError(
            f"manifest 参数 JSON 格式非法：{exc.msg}",
            code="INVALID_MANIFEST",
        ) from exc

    def _validate_item(raw_obj: Any, label: str) -> AssetUploadManifestItem:
        if not isinstance(raw_obj, dict):
            raise BadRequestError(
                f"manifest 条目（{label}）必须为 JSON 对象",
                code="INVALID_MANIFEST",
            )
        try:
            return AssetUploadManifestItem.model_validate(raw_obj)
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else None
            msg = first.get("msg", str(exc)) if isinstance(first, dict) else str(exc)
            raise BadRequestError(
                f"manifest 条目（{label}）参数校验失败：{msg}",
                code="INVALID_MANIFEST",
            ) from exc

    if isinstance(parsed, list):
        return [_validate_item(entry, f"#{idx + 1}") for idx, entry in enumerate(parsed)], None

    if isinstance(parsed, dict):
        if "items" in parsed and isinstance(parsed["items"], list) and len(parsed) == 1:
            return (
                [
                    _validate_item(entry, f"#{idx + 1}")
                    for idx, entry in enumerate(parsed["items"])
                ],
                None,
            )
        mapped: dict[str, AssetUploadManifestItem] = {}
        for key, value in parsed.items():
            if not isinstance(key, str) or not key.strip():
                raise BadRequestError("manifest 映射键名必须为非空文件名", code="INVALID_MANIFEST")
            item = _validate_item(value, key)
            mapped[key.strip()] = item
            base = key.replace("\\", "/").rsplit("/", 1)[-1].strip()
            if base and base not in mapped:
                mapped[base] = item
        return None, mapped

    raise BadRequestError(
        "manifest 必须为 JSON 数组或以文件名为键的 JSON 对象",
        code="INVALID_MANIFEST",
    )


def _match_manifest_entry(
    *,
    index: int,
    raw_filename: str | None,
    manifest_list: list[AssetUploadManifestItem] | None,
    manifest_map: dict[str, AssetUploadManifestItem] | None,
) -> AssetUploadManifestItem | None:
    cleaned_name = (raw_filename or "").strip()
    basename = cleaned_name.replace("\\", "/").rsplit("/", 1)[-1].strip() if cleaned_name else ""

    if manifest_map is not None:
        if cleaned_name and cleaned_name in manifest_map:
            return manifest_map[cleaned_name]
        if basename and basename in manifest_map:
            return manifest_map[basename]
        return None

    if manifest_list is not None:
        has_named_entries = any(item.filename is not None for item in manifest_list)
        if has_named_entries:
            for item in manifest_list:
                if item.filename is None:
                    continue
                item_base = item.filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
                if (cleaned_name and item.filename == cleaned_name) or (
                    basename and (item.filename == basename or item_base == basename)
                ):
                    return item
        if index < len(manifest_list):
            candidate = manifest_list[index]
            if candidate.filename is None:
                return candidate
        return None

    return None


@dataclass(frozen=True, slots=True)
class AssetBinaryTarget:
    """Resolved on-disk file information for streaming original or thumbnail binaries."""

    path: Path
    media_type: str
    original_name: str
    etag: str


class AssetService:
    """Per-game DAM service enforcing physical isolation, SHA-256 dedupe, and cover cleanup."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        settings_service: SettingsService | None = None,
        vector_service: AssetVectorService | None = None,
        job_manager: JobManager | None = None,
        max_asset_size_bytes: int = 50 * 1024 * 1024,
        max_assets_per_upload_batch: int = 100,
        thumb_max_edge: int = 400,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._settings_service = settings_service
        self._vector_service = vector_service
        self._job_manager = job_manager
        self._max_asset_size_bytes = max_asset_size_bytes
        self._max_assets_per_upload_batch = max_assets_per_upload_batch
        self._thumb_max_edge = thumb_max_edge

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
        if self._job_manager is not None:
            await self._job_manager._ensure_game_recovered(ctx)
        return safe_id, record, ctx

    async def _read_upload_bounded(self, upload: UploadFile) -> bytes:
        """Read UploadFile in chunks up to max_asset_size_bytes + 1 to fail fast on huge files."""
        buf = bytearray()
        limit = self._max_asset_size_bytes
        while True:
            chunk = await upload.read(UPLOAD_READ_CHUNK_BYTES)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > limit:
                max_mb = max(1, limit // (1024 * 1024))
                raise BadRequestError(
                    f"图片文件超过单文件大小上限（{max_mb} MB）",
                    code="FILE_TOO_LARGE",
                    details={"maxBytes": limit},
                )
        return bytes(buf)

    async def upload_assets(
        self,
        game_id: str,
        *,
        files: list[UploadFile],
        entity_id: str | None = None,
        asset_role: AssetRole | None = None,
        note: str = "",
        tags: list[str] | None = None,
        auto_vlm: bool = False,
        manifest: str | None = None,
    ) -> AssetUploadResponse:
        """Upload images with per-file manifest, batch limits, SHA-256 dedupe, and auto-VLM."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        if not files:
            raise BadRequestError("请至少选择一个图片文件上传", code="NO_FILES_PROVIDED")
        if len(files) > self._max_assets_per_upload_batch:
            raise BadRequestError(
                f"单次批量上传最多支持 {self._max_assets_per_upload_batch} 张图片素材，请分批上传",
                code="TOO_MANY_FILES",
                details={
                    "maxFiles": self._max_assets_per_upload_batch,
                    "receivedFiles": len(files),
                },
            )

        manifest_list, manifest_map = _parse_asset_upload_manifest(manifest)

        safe_entity_id: str | None = None
        effective_role: AssetRole = asset_role or "other"
        cleaned_note = note.strip()[:500]
        if entity_id is not None and entity_id.strip():
            safe_entity_id = validate_entity_id(entity_id.strip())
            await ctx.run_read(
                lambda conn: self._ensure_entities_exist_sync(
                    conn,
                    game_id=safe_game_id,
                    entity_ids=[safe_entity_id],
                )
            )

        normalized_tags: list[str] = []
        if tags:
            try:
                normalized_tags = normalize_tags(tags)
            except ValueError as exc:
                raise BadRequestError(str(exc), code="INVALID_TAGS") from exc

        results: list[AssetUploadItemResult] = []
        caption_added_asset_ids: set[str] = set()
        created_count = 0
        duplicate_count = 0
        failed_count = 0

        for idx, upload in enumerate(files):
            display_name = (upload.filename or "").strip() or "未命名图片"
            try:
                manifest_entry = _match_manifest_entry(
                    index=idx,
                    raw_filename=upload.filename,
                    manifest_list=manifest_list,
                    manifest_map=manifest_map,
                )

                file_bindings: list[AssetEntityBindingInput] = []
                if manifest_entry is not None and manifest_entry.bindings is not None:
                    file_bindings = list(manifest_entry.bindings)
                elif manifest_entry is not None and manifest_entry.entityId is not None:
                    file_bindings = [
                        AssetEntityBindingInput(
                            entityId=manifest_entry.entityId,
                            assetRole=manifest_entry.assetRole or effective_role,
                            note=(
                                manifest_entry.note
                                if manifest_entry.note is not None
                                else cleaned_note
                            ),
                        )
                    ]
                elif safe_entity_id is not None:
                    file_bindings = [
                        AssetEntityBindingInput(
                            entityId=safe_entity_id,
                            assetRole=effective_role,
                            note=cleaned_note,
                        )
                    ]

                file_tags = (
                    list(manifest_entry.tags)
                    if (manifest_entry is not None and manifest_entry.tags is not None)
                    else normalized_tags
                )
                file_caption = (
                    manifest_entry.vlmCaption
                    if (manifest_entry is not None and manifest_entry.vlmCaption)
                    else ""
                )
                file_caption_source: VlmCaptionSource = (
                    (manifest_entry.captionSource or "imported")
                    if (manifest_entry is not None and file_caption)
                    else "none"
                )
                set_as_cover = bool(manifest_entry and manifest_entry.setAsEntityCover)

                raw_bytes = await self._read_upload_bounded(upload)
                processed = await asyncio.to_thread(
                    process_image_bytes,
                    raw_bytes,
                    thumb_max_edge=self._thumb_max_edge,
                )
                raw_display_name = (
                    manifest_entry.originalName
                    if (manifest_entry is not None and manifest_entry.originalName)
                    else upload.filename
                )
                original_name = _sanitize_original_filename(raw_display_name, processed.ext)
                item_result, caption_added = await self._store_single_processed_asset(
                    ctx,
                    game_id=safe_game_id,
                    game_cover_asset_id=game_record.cover_asset_id,
                    original_name=original_name,
                    raw_bytes=raw_bytes,
                    processed=processed,
                    bindings=file_bindings,
                    tags=file_tags,
                    vlm_caption=file_caption,
                    vlm_caption_source=file_caption_source,
                    set_as_entity_cover=set_as_cover,
                )
                results.append(item_result)
                if caption_added and item_result.asset is not None:
                    caption_added_asset_ids.add(item_result.asset.id)
                if item_result.status == "created":
                    created_count += 1
                elif item_result.status == "duplicate":
                    duplicate_count += 1
                else:
                    failed_count += 1
            except AppError as exc:
                failed_count += 1
                results.append(
                    AssetUploadItemResult(
                        filename=display_name,
                        status="failed",
                        duplicate=False,
                        bindingAdded=False,
                        message=exc.message,
                        errorCode=exc.code,
                        asset=None,
                    )
                )
            except Exception as exc:
                logger.exception(
                    "Unexpected error uploading file '%s' to game %s",
                    display_name,
                    safe_game_id,
                )
                failed_count += 1
                results.append(
                    AssetUploadItemResult(
                        filename=display_name,
                        status="failed",
                        duplicate=False,
                        bindingAdded=False,
                        message=f"上传处理失败：{exc}",
                        errorCode="UPLOAD_FAILED",
                        asset=None,
                    )
                )
            finally:
                try:
                    await upload.close()
                except Exception:
                    pass

        vlm_job_id: str | None = None
        vlm_job: JobResponse | None = None
        vlm_warning: str | None = None
        queued_vlm_ids: set[str] = set()

        if auto_vlm and self._job_manager is not None:
            eligible_vlm_ids: list[str] = []
            seen_vlm: set[str] = set()
            for item in results:
                if item.asset is None:
                    continue
                aid = item.asset.id
                if aid in seen_vlm:
                    continue
                # Never overwrite protected manual/imported captions during auto-VLM.
                if (
                    item.asset.vlmCaptionSource in ("manual", "imported")
                    and item.asset.vlmCaption.strip()
                ):
                    continue
                # Enqueue created assets plus duplicate hits that are untagged or failed.
                if item.status == "created" or (
                    item.status == "duplicate" and item.asset.vlmStatus in ("none", "error")
                ):
                    seen_vlm.add(aid)
                    eligible_vlm_ids.append(aid)

            if eligible_vlm_ids:
                try:
                    batch_res = await self._job_manager.enqueue_vlm_batch(
                        safe_game_id,
                        VlmBatchRequest(assetIds=eligible_vlm_ids, force=False),
                    )
                    vlm_job_id = batch_res.jobId
                    vlm_job = batch_res.job
                    queued_vlm_ids = set(batch_res.queuedAssetIds)
                    if queued_vlm_ids:
                        for item in results:
                            if item.asset is not None and item.asset.id in queued_vlm_ids:
                                item.asset.vlmStatus = "queued"
                                item.asset.vlmError = None
                except ModelNotConfiguredError:
                    vlm_warning = (
                        "素材已上传成功，但尚未配置 VLM 视觉理解模型，暂未启动自动打标，"
                        "请前往「模型与系统设置」完成配置"
                    )
                except AppError as exc:
                    vlm_warning = f"素材已上传成功，但启动自动 VLM 打标失败：{exc.message}"

        vector_sync: VectorSyncResponse | None = None
        if self._vector_service is not None:
            is_multimodal_embedding = False
            if self._settings_service is not None:
                raw_models = await self._settings_service.get_raw_models_config()
                is_multimodal_embedding = (
                    raw_models.embedding.protocol == "vllm_multimodal"
                    and bool(
                        raw_models.embedding.base_url.strip()
                        and raw_models.embedding.model.strip()
                    )
                )

            sync_ids: list[str] = []
            seen_sync: set[str] = set()
            for item in results:
                if item.asset is None:
                    continue
                aid = item.asset.id
                if aid in queued_vlm_ids or aid in seen_sync:
                    continue
                has_metadata = (
                    (
                        item.status == "created"
                        and (
                            is_multimodal_embedding
                            or bool(item.asset.tags)
                            or item.bindingAdded
                            or bool(item.asset.vlmCaption.strip())
                        )
                    )
                    or (
                        item.status == "duplicate"
                        and (item.bindingAdded or aid in caption_added_asset_ids)
                    )
                )
                if has_metadata:
                    seen_sync.add(aid)
                    sync_ids.append(aid)
            if sync_ids:
                vector_sync = await self._vector_service.sync_assets(
                    safe_game_id,
                    sync_ids,
                    strict=False,
                )

        if created_count >= 10:
            await ctx.checkpoint_wal()

        return AssetUploadResponse(
            items=results,
            totalCount=len(results),
            createdCount=created_count,
            duplicateCount=duplicate_count,
            failedCount=failed_count,
            vlmJobId=vlm_job_id,
            vlmJob=vlm_job,
            vlmWarning=vlm_warning,
            vectorSync=vector_sync,
        )

    async def _store_single_processed_asset(
        self,
        ctx: GameContext,
        *,
        game_id: str,
        game_cover_asset_id: str | None,
        original_name: str,
        raw_bytes: bytes,
        processed: ProcessedImage,
        bindings: list[AssetEntityBindingInput],
        tags: list[str],
        vlm_caption: str = "",
        vlm_caption_source: VlmCaptionSource = "none",
        set_as_entity_cover: bool = False,
    ) -> tuple[AssetUploadItemResult, bool]:
        """Persist a validated image inside the per-game write lock with SHA-256 deduplication."""

        def _persist(conn: sqlite3.Connection) -> tuple[AssetUploadItemResult, bool]:
            now = utc_now_iso()
            binding_entity_ids = [b.entityId for b in bindings]
            if binding_entity_ids:
                self._ensure_entities_exist_sync(
                    conn,
                    game_id=game_id,
                    entity_ids=binding_entity_ids,
                )

            existing = conn.execute(
                "SELECT id, vlm_caption, vlm_caption_source FROM assets WHERE sha256 = ?",
                (processed.sha256,),
            ).fetchone()

            if existing is not None:
                existing_id = str(existing["id"])
                binding_added = False
                for binding in bindings:
                    added = self._attach_binding_if_absent_sync(
                        conn,
                        asset_id=existing_id,
                        entity_id=binding.entityId,
                        asset_role=binding.assetRole,
                        note=binding.note,
                        now=now,
                    )
                    if added:
                        binding_added = True

                caption_added = False
                existing_caption = str(existing["vlm_caption"] or "")
                existing_source = str(existing["vlm_caption_source"] or "none")
                if (
                    vlm_caption
                    and not existing_caption.strip()
                    and existing_source == "none"
                ):
                    conn.execute(
                        """
                        UPDATE assets
                        SET vlm_caption = ?, vlm_caption_source = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (vlm_caption, vlm_caption_source, now, existing_id),
                    )
                    caption_added = True
                elif binding_added:
                    conn.execute(
                        "UPDATE assets SET updated_at = ? WHERE id = ?",
                        (now, existing_id),
                    )

                if set_as_entity_cover and bindings:
                    conn.execute(
                        "UPDATE entities SET cover_asset_id = ?, updated_at = ? WHERE id = ?",
                        (existing_id, now, bindings[0].entityId),
                    )

                detail = self._get_asset_detail_sync(
                    conn,
                    game_id=game_id,
                    asset_id=existing_id,
                    game_cover_asset_id=game_cover_asset_id,
                )
                msg = (
                    "已存在相同素材，已复用并关联至当前实体"
                    if binding_added
                    else "已存在相同素材，已复用已有资产"
                )
                return (
                    AssetUploadItemResult(
                        filename=original_name,
                        status="duplicate",
                        duplicate=True,
                        bindingAdded=binding_added,
                        message=msg,
                        asset=detail,
                    ),
                    caption_added,
                )

            asset_id = str(uuid.uuid4())
            storage_name = f"{asset_id}.{processed.ext}"
            thumb_name = f"{asset_id}.webp"
            asset_path = ctx.resolve_subpath("assets", storage_name)
            thumb_path = ctx.resolve_subpath("thumbs", thumb_name)

            # Write lossless original and WebP thumbnail atomically; roll back on DB error.
            written_paths: list[Path] = []
            try:
                write_bytes_atomic(asset_path, raw_bytes)
                written_paths.append(asset_path)
                write_bytes_atomic(thumb_path, processed.thumb_bytes)
                written_paths.append(thumb_path)

                conn.execute(
                    """
                    INSERT INTO assets (
                        id, original_name, storage_name, thumb_name, mime_type,
                        file_size, width, height, sha256, tags_json,
                        vlm_caption, vlm_caption_source, vlm_status, vlm_error,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', NULL, ?, ?)
                    """,
                    (
                        asset_id,
                        original_name,
                        storage_name,
                        thumb_name,
                        processed.mime_type,
                        processed.file_size,
                        processed.width,
                        processed.height,
                        processed.sha256,
                        json.dumps(tags, ensure_ascii=False),
                        vlm_caption,
                        vlm_caption_source if vlm_caption else "none",
                        now,
                        now,
                    ),
                )

                binding_added = False
                for binding in bindings:
                    added = self._attach_binding_if_absent_sync(
                        conn,
                        asset_id=asset_id,
                        entity_id=binding.entityId,
                        asset_role=binding.assetRole,
                        note=binding.note,
                        now=now,
                    )
                    if added:
                        binding_added = True

                if set_as_entity_cover and bindings:
                    conn.execute(
                        "UPDATE entities SET cover_asset_id = ?, updated_at = ? WHERE id = ?",
                        (asset_id, now, bindings[0].entityId),
                    )

                detail = self._get_asset_detail_sync(
                    conn,
                    game_id=game_id,
                    asset_id=asset_id,
                    game_cover_asset_id=game_cover_asset_id,
                )
            except Exception:
                for path in written_paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as cleanup_err:
                        logger.warning(
                            "Failed to roll back partial file %s: %s",
                            path,
                            cleanup_err,
                        )
                raise

            return (
                AssetUploadItemResult(
                    filename=original_name,
                    status="created",
                    duplicate=False,
                    bindingAdded=binding_added,
                    message="上传成功",
                    asset=detail,
                ),
                bool(vlm_caption),
            )

        return await ctx.run_write(_persist)

    async def list_assets(
        self,
        game_id: str,
        *,
        entity_id: str | None = None,
        asset_role: AssetRole | None = None,
        vlm_status: VlmStatus | None = None,
        tag: str | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 24,
    ) -> AssetListResponse:
        """List assets in a single game with multi-facet filtering and pagination."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)

        filter_unassigned = False
        safe_entity_id: str | None = None
        if entity_id is not None and entity_id.strip():
            cleaned_entity_filter = entity_id.strip()
            if cleaned_entity_filter == UNASSIGNED_ENTITY_FILTER:
                filter_unassigned = True
            else:
                safe_entity_id = validate_entity_id(cleaned_entity_filter)

        cleaned_tag = tag.strip().casefold() if tag and tag.strip() else None
        cleaned_q = q.strip().casefold() if q and q.strip() else None
        global_dim: int | None = None
        global_model: str | None = None
        global_protocol: EmbeddingProtocol | None = None
        if self._settings_service is not None:
            raw_models = await self._settings_service.get_raw_models_config()
            global_dim = raw_models.embedding.dimensions
            global_model = raw_models.embedding.model.strip() or None
            global_protocol = raw_models.embedding.protocol if global_model else None

        return await ctx.run_read(
            lambda conn: self._list_assets_sync(
                conn,
                game_id=safe_game_id,
                game_cover_asset_id=game_record.cover_asset_id,
                global_dim=global_dim,
                global_model=global_model,
                global_protocol=global_protocol,
                filter_unassigned=filter_unassigned,
                entity_id=safe_entity_id,
                asset_role=asset_role,
                vlm_status=vlm_status,
                tag_lower=cleaned_tag,
                query_lower=cleaned_q,
                page=page,
                page_size=page_size,
            )
        )

    async def get_asset(self, game_id: str, asset_id: str) -> AssetDetailResponse:
        """Fetch full visual asset detail including all entity bindings and cover flags."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        safe_asset_id = validate_asset_id(asset_id)

        return await ctx.run_read(
            lambda conn: self._get_asset_detail_sync(
                conn,
                game_id=safe_game_id,
                asset_id=safe_asset_id,
                game_cover_asset_id=game_record.cover_asset_id,
            )
        )

    async def update_asset(
        self,
        game_id: str,
        asset_id: str,
        payload: AssetUpdateRequest,
    ) -> AssetDetailResponse:
        """Update mutable asset metadata (originalName, tags, vlmCaption)."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        safe_asset_id = validate_asset_id(asset_id)

        def _update(conn: sqlite3.Connection) -> AssetDetailResponse:
            existing = conn.execute(
                "SELECT id, vlm_caption FROM assets WHERE id = ?",
                (safe_asset_id,),
            ).fetchone()
            if existing is None:
                raise NotFoundError(
                    f"未找到图片素材：{safe_asset_id}",
                    code="ASSET_NOT_FOUND",
                    details={"gameId": safe_game_id, "assetId": safe_asset_id},
                )

            fields_set = payload.model_fields_set
            assignments: list[str] = []
            params: list[Any] = []

            if "originalName" in fields_set and payload.originalName is not None:
                assignments.append("original_name = ?")
                params.append(payload.originalName)
            if "tags" in fields_set and payload.tags is not None:
                assignments.append("tags_json = ?")
                params.append(json.dumps(payload.tags, ensure_ascii=False))
            if "vlmCaption" in fields_set and payload.vlmCaption is not None:
                assignments.append("vlm_caption = ?")
                params.append(payload.vlmCaption)
                next_source: VlmCaptionSource = (
                    "none"
                    if not payload.vlmCaption.strip()
                    else (payload.captionSource or "manual")
                )
                assignments.append("vlm_caption_source = ?")
                params.append(next_source)
            elif (
                "captionSource" in fields_set
                and payload.captionSource is not None
                and str(existing["vlm_caption"] or "").strip()
            ):
                assignments.append("vlm_caption_source = ?")
                params.append(payload.captionSource)

            if assignments:
                assignments.append("updated_at = ?")
                params.append(utc_now_iso())
                params.append(safe_asset_id)
                conn.execute(
                    f"UPDATE assets SET {', '.join(assignments)} WHERE id = ?",
                    params,
                )

            return self._get_asset_detail_sync(
                conn,
                game_id=safe_game_id,
                asset_id=safe_asset_id,
                game_cover_asset_id=game_record.cover_asset_id,
            )

        should_resync_vector = bool(
            {"tags", "vlmCaption"} & payload.model_fields_set
        )
        detail = await ctx.run_write(_update)
        if should_resync_vector and self._vector_service is not None:
            detail.vectorSync = await self._vector_service.sync_assets(
                safe_game_id,
                [safe_asset_id],
                strict=False,
            )
        return detail

    async def replace_asset_entities(
        self,
        game_id: str,
        asset_id: str,
        payload: AssetEntitiesPutRequest,
    ) -> AssetDetailResponse:
        """Replace all (entityId, assetRole) bindings for a single asset."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        safe_asset_id = validate_asset_id(asset_id)

        def _replace(conn: sqlite3.Connection) -> AssetDetailResponse:
            existing = conn.execute(
                "SELECT id FROM assets WHERE id = ?",
                (safe_asset_id,),
            ).fetchone()
            if existing is None:
                raise NotFoundError(
                    f"未找到图片素材：{safe_asset_id}",
                    code="ASSET_NOT_FOUND",
                    details={"gameId": safe_game_id, "assetId": safe_asset_id},
                )

            target_entity_ids = [b.entityId for b in payload.bindings]
            if target_entity_ids:
                self._ensure_entities_exist_sync(
                    conn,
                    game_id=safe_game_id,
                    entity_ids=target_entity_ids,
                )

            existing_created_rows = conn.execute(
                """
                SELECT entity_id, asset_role, created_at
                FROM asset_entities
                WHERE asset_id = ?
                """,
                (safe_asset_id,),
            ).fetchall()
            preserved_created = {
                (str(r["entity_id"]), str(r["asset_role"])): str(r["created_at"])
                for r in existing_created_rows
            }

            now = utc_now_iso()
            conn.execute("DELETE FROM asset_entities WHERE asset_id = ?", (safe_asset_id,))
            for binding in payload.bindings:
                created_at = preserved_created.get((binding.entityId, binding.assetRole), now)
                conn.execute(
                    """
                    INSERT INTO asset_entities (
                        asset_id, entity_id, asset_role, note, sort_order, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        safe_asset_id,
                        binding.entityId,
                        binding.assetRole,
                        binding.note,
                        binding.sortOrder,
                        created_at,
                    ),
                )

            conn.execute(
                "UPDATE assets SET updated_at = ? WHERE id = ?",
                (now, safe_asset_id),
            )
            return self._get_asset_detail_sync(
                conn,
                game_id=safe_game_id,
                asset_id=safe_asset_id,
                game_cover_asset_id=game_record.cover_asset_id,
            )

        detail = await ctx.run_write(_replace)
        if self._vector_service is not None:
            detail.vectorSync = await self._vector_service.sync_assets(
                safe_game_id,
                [safe_asset_id],
                strict=False,
            )
        return detail

    async def delete_asset(self, game_id: str, asset_id: str) -> DeleteResultResponse:
        """Delete an asset, clear dangling entity/game cover references, and remove disk files."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        safe_asset_id = validate_asset_id(asset_id)

        def _delete(conn: sqlite3.Connection) -> tuple[Path, Path, Path]:
            row = conn.execute(
                "SELECT storage_name, thumb_name FROM assets WHERE id = ?",
                (safe_asset_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到图片素材：{safe_asset_id}",
                    code="ASSET_NOT_FOUND",
                    details={"gameId": safe_game_id, "assetId": safe_asset_id},
                )

            asset_path = ctx.resolve_subpath("assets", str(row["storage_name"]))
            thumb_path = ctx.resolve_subpath("thumbs", str(row["thumb_name"]))
            mm_cache_path = ctx.resolve_subpath("mmCache", multimodal_cache_filename(safe_asset_id))
            now = utc_now_iso()

            conn.execute(
                """
                UPDATE entities
                SET cover_asset_id = NULL, updated_at = ?
                WHERE cover_asset_id = ?
                """,
                (now, safe_asset_id),
            )
            delete_asset_vectors_sync(conn, [safe_asset_id])
            conn.execute("DELETE FROM assets WHERE id = ?", (safe_asset_id,))
            return asset_path, thumb_path, mm_cache_path

        asset_path, thumb_path, mm_cache_path = await ctx.run_write(_delete)

        if game_record.cover_asset_id == safe_asset_id:
            await self._global_db.update_game(safe_game_id, {"cover_asset_id": None})

        await asyncio.to_thread(self._remove_files_sync, [asset_path, thumb_path, mm_cache_path])
        return DeleteResultResponse(deleted=True, id=safe_asset_id)

    async def batch_bind_entities(
        self,
        game_id: str,
        payload: AssetBatchEntitiesRequest,
    ) -> AssetBatchEntitiesResponse:
        """Additively bind multiple assets to an entity + role without wiping existing links."""
        safe_game_id, _game_record, ctx = await self._resolve_game_context(game_id)

        def _batch_bind(conn: sqlite3.Connection) -> AssetBatchEntitiesResponse:
            self._ensure_entities_exist_sync(
                conn,
                game_id=safe_game_id,
                entity_ids=[payload.entityId],
            )
            existing_ids = self._fetch_existing_asset_ids_sync(conn, payload.assetIds)
            missing_ids = [aid for aid in payload.assetIds if aid not in existing_ids]

            now = utc_now_iso()
            added_count = 0
            skipped_count = 0
            updated_asset_ids: list[str] = []

            for aid in payload.assetIds:
                if aid not in existing_ids:
                    continue
                added = self._attach_binding_if_absent_sync(
                    conn,
                    asset_id=aid,
                    entity_id=payload.entityId,
                    asset_role=payload.assetRole,
                    note=payload.note,
                    now=now,
                )
                if added:
                    added_count += 1
                    updated_asset_ids.append(aid)
                else:
                    skipped_count += 1

            if updated_asset_ids:
                placeholders = ", ".join("?" for _ in updated_asset_ids)
                conn.execute(
                    f"UPDATE assets SET updated_at = ? WHERE id IN ({placeholders})",
                    [now, *updated_asset_ids],
                )

            return (
                AssetBatchEntitiesResponse(
                    updatedCount=len(updated_asset_ids),
                    addedBindingCount=added_count,
                    skippedCount=skipped_count,
                    missingAssetIds=missing_ids,
                ),
                updated_asset_ids,
            )

        response, updated_asset_ids = await ctx.run_write(_batch_bind)
        if updated_asset_ids and self._vector_service is not None:
            response.vectorSync = await self._vector_service.sync_assets(
                safe_game_id,
                updated_asset_ids,
                strict=False,
            )
        return response

    async def batch_update_tags(
        self,
        game_id: str,
        payload: AssetBatchTagsRequest,
    ) -> AssetBatchTagsResponse:
        """Add and/or remove tags across multiple assets atomically."""
        safe_game_id, _game_record, ctx = await self._resolve_game_context(game_id)
        remove_keys = {t.casefold() for t in payload.removeTags}

        def _batch_tags(conn: sqlite3.Connection) -> AssetBatchTagsResponse:
            placeholders = ", ".join("?" for _ in payload.assetIds)
            rows = conn.execute(
                f"SELECT id, tags_json FROM assets WHERE id IN ({placeholders})",
                payload.assetIds,
            ).fetchall()
            found_map = {str(r["id"]): _parse_json_list(r["tags_json"]) for r in rows}
            missing_ids = [aid for aid in payload.assetIds if aid not in found_map]

            now = utc_now_iso()
            updated_asset_ids: list[str] = []
            for aid in payload.assetIds:
                current_tags = found_map.get(aid)
                if current_tags is None:
                    continue
                next_tags = [t for t in current_tags if t.casefold() not in remove_keys]
                existing_keys = {t.casefold() for t in next_tags}
                for tag_to_add in payload.addTags:
                    key = tag_to_add.casefold()
                    if key not in existing_keys:
                        next_tags.append(tag_to_add)
                        existing_keys.add(key)
                try:
                    next_tags = normalize_tags(next_tags)
                except ValueError as exc:
                    raise BadRequestError(
                        f"素材 {aid} 更新标签后超出限制：{exc}",
                        code="INVALID_TAGS",
                        details={"assetId": aid},
                    ) from exc

                if next_tags != current_tags:
                    conn.execute(
                        "UPDATE assets SET tags_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(next_tags, ensure_ascii=False), now, aid),
                    )
                    updated_asset_ids.append(aid)

            return (
                AssetBatchTagsResponse(
                    updatedCount=len(updated_asset_ids),
                    missingAssetIds=missing_ids,
                ),
                updated_asset_ids,
            )

        response, updated_asset_ids = await ctx.run_write(_batch_tags)
        if updated_asset_ids and self._vector_service is not None:
            response.vectorSync = await self._vector_service.sync_assets(
                safe_game_id,
                updated_asset_ids,
                strict=False,
            )
        return response

    async def batch_delete_assets(
        self,
        game_id: str,
        payload: AssetBatchDeleteRequest,
    ) -> AssetBatchDeleteResponse:
        """Atomically delete multiple assets, clear cover references, and remove disk files."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)

        def _batch_delete(
            conn: sqlite3.Connection,
        ) -> tuple[list[str], list[str], list[Path]]:
            placeholders = ", ".join("?" for _ in payload.assetIds)
            rows = conn.execute(
                f"SELECT id, storage_name, thumb_name FROM assets WHERE id IN ({placeholders})",
                payload.assetIds,
            ).fetchall()
            found_map = {str(r["id"]): r for r in rows}
            deleted_ids = [aid for aid in payload.assetIds if aid in found_map]
            missing_ids = [aid for aid in payload.assetIds if aid not in found_map]

            paths_to_remove: list[Path] = []
            if deleted_ids:
                del_placeholders = ", ".join("?" for _ in deleted_ids)
                now = utc_now_iso()
                conn.execute(
                    f"""
                    UPDATE entities
                    SET cover_asset_id = NULL, updated_at = ?
                    WHERE cover_asset_id IN ({del_placeholders})
                    """,
                    [now, *deleted_ids],
                )
                delete_asset_vectors_sync(conn, deleted_ids)
                conn.execute(
                    f"DELETE FROM assets WHERE id IN ({del_placeholders})",
                    deleted_ids,
                )
                for aid in deleted_ids:
                    row = found_map[aid]
                    paths_to_remove.append(ctx.resolve_subpath("assets", str(row["storage_name"])))
                    paths_to_remove.append(ctx.resolve_subpath("thumbs", str(row["thumb_name"])))
                    paths_to_remove.append(
                        ctx.resolve_subpath("mmCache", multimodal_cache_filename(aid))
                    )

            return deleted_ids, missing_ids, paths_to_remove

        deleted_ids, missing_ids, paths_to_remove = await ctx.run_write(_batch_delete)

        if game_record.cover_asset_id and game_record.cover_asset_id in deleted_ids:
            await self._global_db.update_game(safe_game_id, {"cover_asset_id": None})

        if paths_to_remove:
            await asyncio.to_thread(self._remove_files_sync, paths_to_remove)
        if len(deleted_ids) >= 10:
            await ctx.checkpoint_wal()

        return AssetBatchDeleteResponse(
            deletedCount=len(deleted_ids),
            deletedIds=deleted_ids,
            missingAssetIds=missing_ids,
        )

    async def resolve_asset_binary(
        self,
        game_id: str,
        asset_id: str,
        *,
        thumb: bool,
    ) -> AssetBinaryTarget:
        """Resolve an asset's original or WebP thumbnail file strictly inside its game dir."""
        safe_game_id, _game_record, ctx = await self._resolve_game_context(game_id)
        safe_asset_id = validate_asset_id(asset_id)

        def _lookup(conn: sqlite3.Connection) -> AssetBinaryTarget:
            row = conn.execute(
                """
                SELECT original_name, storage_name, thumb_name, mime_type, sha256
                FROM assets
                WHERE id = ?
                """,
                (safe_asset_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(
                    f"未找到图片素材：{safe_asset_id}",
                    code="ASSET_NOT_FOUND",
                    details={"gameId": safe_game_id, "assetId": safe_asset_id},
                )

            if thumb:
                path = ctx.resolve_subpath("thumbs", str(row["thumb_name"]))
                media_type = "image/webp"
                etag = f'"{row["sha256"]}-thumb"'
            else:
                path = ctx.resolve_subpath("assets", str(row["storage_name"]))
                media_type = str(row["mime_type"])
                etag = f'"{row["sha256"]}"'

            if not path.is_file():
                raise NotFoundError(
                    "图片素材文件在磁盘上缺失",
                    code="ASSET_FILE_NOT_FOUND",
                    details={"gameId": safe_game_id, "assetId": safe_asset_id, "thumb": thumb},
                )

            return AssetBinaryTarget(
                path=path,
                media_type=media_type,
                original_name=str(row["original_name"]),
                etag=etag,
            )

        return await ctx.run_read(_lookup)

    # ---- Synchronous SQLite & filesystem helpers ----

    @staticmethod
    def _remove_files_sync(paths: list[Path]) -> None:
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Failed to remove asset file %s: %s", path, exc)

    @staticmethod
    def _fetch_existing_asset_ids_sync(
        conn: sqlite3.Connection,
        asset_ids: list[str],
    ) -> set[str]:
        if not asset_ids:
            return set()
        placeholders = ", ".join("?" for _ in asset_ids)
        rows = conn.execute(
            f"SELECT id FROM assets WHERE id IN ({placeholders})",
            asset_ids,
        ).fetchall()
        return {str(r["id"]) for r in rows}

    @staticmethod
    def _ensure_entities_exist_sync(
        conn: sqlite3.Connection,
        *,
        game_id: str,
        entity_ids: list[str],
    ) -> None:
        unique_ids = list(dict.fromkeys(entity_ids))
        if not unique_ids:
            return
        placeholders = ", ".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"SELECT id FROM entities WHERE id IN ({placeholders})",
            unique_ids,
        ).fetchall()
        existing = {str(r["id"]) for r in rows}
        missing = [eid for eid in unique_ids if eid not in existing]
        if missing:
            raise NotFoundError(
                "指定的实体在当前游戏项目中不存在",
                code="ENTITY_NOT_FOUND",
                details={"gameId": game_id, "missingEntityIds": missing},
            )

    @staticmethod
    def _attach_binding_if_absent_sync(
        conn: sqlite3.Connection,
        *,
        asset_id: str,
        entity_id: str,
        asset_role: AssetRole,
        note: str,
        now: str,
    ) -> bool:
        existing = conn.execute(
            """
            SELECT 1 FROM asset_entities
            WHERE asset_id = ? AND entity_id = ? AND asset_role = ?
            """,
            (asset_id, entity_id, asset_role),
        ).fetchone()
        if existing is not None:
            return False

        next_order_row = conn.execute(
            """
            SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order
            FROM asset_entities
            WHERE entity_id = ?
            """,
            (entity_id,),
        ).fetchone()
        sort_order = int(next_order_row["next_order"]) if next_order_row is not None else 0

        conn.execute(
            """
            INSERT INTO asset_entities (
                asset_id, entity_id, asset_role, note, sort_order, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (asset_id, entity_id, asset_role, note, sort_order, now),
        )
        return True

    @staticmethod
    def _load_bindings_by_asset_sync(
        conn: sqlite3.Connection,
        *,
        game_id: str,
        asset_ids: list[str],
    ) -> dict[str, list[AssetEntityBindingResponse]]:
        if not asset_ids:
            return {}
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
                    _build_asset_thumb_url(game_id, str(explicit_cover))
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
    def _load_cover_entities_by_asset_sync(
        conn: sqlite3.Connection,
        asset_ids: list[str],
    ) -> dict[str, list[str]]:
        if not asset_ids:
            return {}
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

    def _build_asset_response(
        self,
        row: sqlite3.Row,
        *,
        game_id: str,
        game_cover_asset_id: str | None,
        bindings: list[AssetEntityBindingResponse],
        cover_entity_ids: list[str],
    ) -> AssetDetailResponse:
        aid = str(row["id"])
        return AssetDetailResponse(
            id=aid,
            originalName=str(row["original_name"]),
            storageName=str(row["storage_name"]),
            thumbName=str(row["thumb_name"]),
            mimeType=str(row["mime_type"]),
            fileSize=int(row["file_size"]),
            width=int(row["width"]),
            height=int(row["height"]),
            sha256=str(row["sha256"]),
            tags=_parse_json_list(row["tags_json"]),
            vlmCaption=str(row["vlm_caption"]),
            vlmCaptionSource=row["vlm_caption_source"],
            vlmStatus=row["vlm_status"],
            vlmError=row["vlm_error"],
            thumbUrl=_build_asset_thumb_url(game_id, aid),
            fileUrl=_build_asset_file_url(game_id, aid),
            refUri=build_ref_uri("asset", aid),
            isGameCover=(game_cover_asset_id == aid),
            coverEntityIds=cover_entity_ids,
            entities=bindings,
            createdAt=str(row["created_at"]),
            updatedAt=str(row["updated_at"]),
        )

    def _get_asset_detail_sync(
        self,
        conn: sqlite3.Connection,
        *,
        game_id: str,
        asset_id: str,
        game_cover_asset_id: str | None,
    ) -> AssetDetailResponse:
        row = conn.execute(
            """
            SELECT
                id, original_name, storage_name, thumb_name, mime_type,
                file_size, width, height, sha256, tags_json,
                vlm_caption, vlm_caption_source, vlm_status, vlm_error,
                created_at, updated_at
            FROM assets
            WHERE id = ?
            """,
            (asset_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(
                f"未找到图片素材：{asset_id}",
                code="ASSET_NOT_FOUND",
                details={"gameId": game_id, "assetId": asset_id},
            )

        bindings_map = self._load_bindings_by_asset_sync(
            conn,
            game_id=game_id,
            asset_ids=[asset_id],
        )
        cover_map = self._load_cover_entities_by_asset_sync(conn, [asset_id])
        return self._build_asset_response(
            row,
            game_id=game_id,
            game_cover_asset_id=game_cover_asset_id,
            bindings=bindings_map.get(asset_id, []),
            cover_entity_ids=cover_map.get(asset_id, []),
        )

    def _list_assets_sync(
        self,
        conn: sqlite3.Connection,
        *,
        game_id: str,
        game_cover_asset_id: str | None,
        global_dim: int | None,
        global_model: str | None = None,
        global_protocol: EmbeddingProtocol | None = None,
        filter_unassigned: bool,
        entity_id: str | None,
        asset_role: AssetRole | None,
        vlm_status: VlmStatus | None,
        tag_lower: str | None,
        query_lower: str | None,
        page: int,
        page_size: int,
    ) -> AssetListResponse:
        # Game-wide summary counts & available tags for filter controls.
        vlm_status_counts: dict[VlmStatus, int] = {status: 0 for status in VLM_STATUSES}
        total_all = 0
        for row in conn.execute(
            "SELECT vlm_status, COUNT(*) AS cnt FROM assets GROUP BY vlm_status"
        ).fetchall():
            cnt = int(row["cnt"])
            total_all += cnt
            st = str(row["vlm_status"])
            if st in vlm_status_counts:
                vlm_status_counts[st] = cnt  # type: ignore[index]

        unassigned_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM assets a
            WHERE NOT EXISTS (
                SELECT 1 FROM asset_entities ae WHERE ae.asset_id = a.id
            )
            """
        ).fetchone()
        unassigned_count = int(unassigned_row["cnt"]) if unassigned_row is not None else 0

        tag_display_map: dict[str, str] = {}
        for row in conn.execute("SELECT tags_json FROM assets").fetchall():
            for t in _parse_json_list(row["tags_json"]):
                key = t.casefold()
                if key not in tag_display_map:
                    tag_display_map[key] = t
        available_tags = sorted(tag_display_map.values(), key=str.casefold)

        # Structured SQL filters.
        where_clauses: list[str] = []
        params: list[Any] = []

        if vlm_status is not None:
            where_clauses.append("a.vlm_status = ?")
            params.append(vlm_status)

        if filter_unassigned:
            where_clauses.append(
                "NOT EXISTS (SELECT 1 FROM asset_entities ae WHERE ae.asset_id = a.id)"
            )
            if asset_role is not None:
                # Unassigned assets have no entity bindings, so combining with assetRole yields 0.
                where_clauses.append("1 = 0")
        elif entity_id is not None and asset_role is not None:
            where_clauses.append(
                """
                EXISTS (
                    SELECT 1 FROM asset_entities ae
                    WHERE ae.asset_id = a.id AND ae.entity_id = ? AND ae.asset_role = ?
                )
                """
            )
            params.extend([entity_id, asset_role])
        elif entity_id is not None:
            where_clauses.append(
                """
                EXISTS (
                    SELECT 1 FROM asset_entities ae
                    WHERE ae.asset_id = a.id AND ae.entity_id = ?
                )
                """
            )
            params.append(entity_id)
        elif asset_role is not None:
            where_clauses.append(
                """
                EXISTS (
                    SELECT 1 FROM asset_entities ae
                    WHERE ae.asset_id = a.id AND ae.asset_role = ?
                )
                """
            )
            params.append(asset_role)

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        candidate_rows = conn.execute(
            f"""
            SELECT
                a.id, a.original_name, a.storage_name, a.thumb_name, a.mime_type,
                a.file_size, a.width, a.height, a.sha256, a.tags_json,
                a.vlm_caption, a.vlm_caption_source, a.vlm_status, a.vlm_error,
                a.created_at, a.updated_at
            FROM assets a
            {where_sql}
            ORDER BY a.created_at DESC, a.id DESC
            """,
            params,
        ).fetchall()

        # Load bindings for candidate rows if needed for text search or final page rendering.
        candidate_ids = [str(r["id"]) for r in candidate_rows]
        bindings_by_asset: dict[str, list[AssetEntityBindingResponse]] = {}
        if query_lower is not None and candidate_ids:
            bindings_by_asset = self._load_bindings_by_asset_sync(
                conn,
                game_id=game_id,
                asset_ids=candidate_ids,
            )

        filtered_rows: list[sqlite3.Row] = []
        for row in candidate_rows:
            tags = _parse_json_list(row["tags_json"])
            if tag_lower is not None:
                if not any(t.casefold() == tag_lower for t in tags):
                    continue
            if query_lower is not None:
                aid = str(row["id"])
                row_bindings = bindings_by_asset.get(aid, [])
                haystacks = [
                    str(row["original_name"]),
                    str(row["vlm_caption"]),
                    *tags,
                    *(b.entity.name for b in row_bindings),
                    *(b.note for b in row_bindings if b.note),
                ]
                if not any(query_lower in text.casefold() for text in haystacks if text):
                    continue
            filtered_rows.append(row)

        total = len(filtered_rows)
        start = (page - 1) * page_size
        page_rows = filtered_rows[start : start + page_size]
        page_ids = [str(r["id"]) for r in page_rows]

        if not bindings_by_asset and page_ids:
            bindings_by_asset = self._load_bindings_by_asset_sync(
                conn,
                game_id=game_id,
                asset_ids=page_ids,
            )
        cover_map = self._load_cover_entities_by_asset_sync(conn, page_ids)

        items: list[AssetItemResponse] = [
            self._build_asset_response(
                row,
                game_id=game_id,
                game_cover_asset_id=game_cover_asset_id,
                bindings=bindings_by_asset.get(str(row["id"]), []),
                cover_entity_ids=cover_map.get(str(row["id"]), []),
            )
            for row in page_rows
        ]

        coverage = read_asset_vector_coverage_sync(
            conn,
            global_dim=global_dim,
            global_model=global_model,
            global_protocol=global_protocol,
        )
        return AssetListResponse(
            items=items,
            total=total,
            page=page,
            pageSize=page_size,
            totalAll=total_all,
            unassignedCount=unassigned_count,
            vlmStatusCounts=vlm_status_counts,
            availableTags=available_tags,
            indexedAssetCount=coverage.indexed_asset_count,
            indexableAssetCount=coverage.indexable_asset_count,
            indexStatus=coverage.index_status,
            embeddingDim=coverage.embedding_dim,
            globalEmbeddingDim=coverage.global_embedding_dim,
        )
