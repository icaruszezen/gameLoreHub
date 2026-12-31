"""Per-game visual assets (DAM) REST endpoints."""

from __future__ import annotations

import json
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

from app.errors import BadRequestError
from app.schemas.assets import (
    AssetBatchDeleteRequest,
    AssetBatchDeleteResponse,
    AssetBatchEntitiesRequest,
    AssetBatchEntitiesResponse,
    AssetBatchTagsRequest,
    AssetBatchTagsResponse,
    AssetDetailResponse,
    AssetEntitiesPutRequest,
    AssetListResponse,
    AssetUpdateRequest,
    AssetUploadResponse,
)
from app.schemas.entities import AssetRole, VlmStatus
from app.schemas.games import DeleteResultResponse
from app.schemas.jobs import VlmBatchRequest, VlmBatchResponse
from app.services.asset_service import AssetService
from app.workers.job_manager import JobManager

router = APIRouter(prefix="/api/v1/games/{game_id}/assets", tags=["assets"])


def _get_asset_service(request: Request) -> AssetService:
    return request.app.state.asset_service


def _get_job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def _parse_upload_tags(raw_tags: str | None) -> list[str]:
    """Parse optional multipart tags field (JSON array string or comma-separated text)."""
    if raw_tags is None:
        return []
    cleaned = raw_tags.strip()
    if not cleaned:
        return []
    if cleaned.startswith("["):
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise BadRequestError(
                "tags 参数 JSON 格式非法",
                code="INVALID_TAGS",
            ) from exc
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise BadRequestError("tags 必须为字符串数组", code="INVALID_TAGS")
        return parsed
    return [part.strip() for part in cleaned.replace("，", ",").split(",") if part.strip()]


def _build_inline_content_disposition(filename: str) -> str:
    safe_ascii = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in {'"', "\\", ";"} else "_"
        for ch in filename
    ).strip() or "asset"
    encoded = quote(filename, safe="")
    return f"inline; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded}"


@router.post(
    "/upload",
    response_model=AssetUploadResponse,
    status_code=status.HTTP_200_OK,
    summary="批量上传图片素材（SHA-256 去重、WebP 缩略图、支持单文件 manifest 与批量上限校验）",
)
async def upload_assets(
    game_id: str,
    request: Request,
    files: Annotated[list[UploadFile], File(description="待上传的一张或多张图片文件")],
    entity_id: Annotated[str | None, Form(alias="entityId")] = None,
    asset_role: Annotated[AssetRole | None, Form(alias="assetRole")] = None,
    note: Annotated[str, Form()] = "",
    tags: Annotated[str | None, Form()] = None,
    auto_vlm: Annotated[bool, Form(alias="autoVlm")] = False,
    manifest: Annotated[
        str | None,
        Form(
            description=(
                "可选单文件元数据清单 JSON（数组按索引/filename 匹配，或以文件名为键的对象，"
                "支持每张图的 bindings/entityId/tags/vlmCaption/captionSource/setAsEntityCover）"
            )
        ),
    ] = None,
) -> AssetUploadResponse:
    """Upload one or more images into the game's isolated DAM storage."""
    parsed_tags = _parse_upload_tags(tags)
    return await _get_asset_service(request).upload_assets(
        game_id,
        files=files,
        entity_id=entity_id,
        asset_role=asset_role,
        note=note,
        tags=parsed_tags,
        auto_vlm=auto_vlm,
        manifest=manifest,
    )


@router.post(
    "/vlm-batch",
    response_model=VlmBatchResponse,
    summary="触发批量异步 VLM 视觉语义打标任务（支持重试失败项与覆盖开关）",
)
async def trigger_vlm_batch(
    game_id: str,
    payload: VlmBatchRequest,
    request: Request,
) -> VlmBatchResponse:
    """Enqueue a concurrency-bounded background VLM tagging job for selected or failed assets."""
    return await _get_job_manager(request).enqueue_vlm_batch(game_id, payload)


@router.post(
    "/batch-entities",
    response_model=AssetBatchEntitiesResponse,
    summary="批量将多张素材追加绑定至指定实体与用途",
)
async def batch_bind_entities(
    game_id: str,
    payload: AssetBatchEntitiesRequest,
    request: Request,
) -> AssetBatchEntitiesResponse:
    """Additively bind multiple assets to an entity and assetRole."""
    return await _get_asset_service(request).batch_bind_entities(game_id, payload)


@router.post(
    "/batch-tags",
    response_model=AssetBatchTagsResponse,
    summary="批量为多张素材追加或移除标签",
)
async def batch_update_tags(
    game_id: str,
    payload: AssetBatchTagsRequest,
    request: Request,
) -> AssetBatchTagsResponse:
    """Add and/or remove tags across multiple assets."""
    return await _get_asset_service(request).batch_update_tags(game_id, payload)


@router.post(
    "/batch-delete",
    response_model=AssetBatchDeleteResponse,
    summary="批量删除图片素材并清理磁盘文件与封面引用",
)
async def batch_delete_assets(
    game_id: str,
    payload: AssetBatchDeleteRequest,
    request: Request,
) -> AssetBatchDeleteResponse:
    """Delete multiple assets and clean up disk files and cover references."""
    return await _get_asset_service(request).batch_delete_assets(game_id, payload)


@router.get(
    "",
    response_model=AssetListResponse,
    summary="分页查询单游戏图片素材列表（支持实体/用途/VLM 状态/标签/关键词筛选）",
)
async def list_assets(
    game_id: str,
    request: Request,
    entity_id: Annotated[str | None, Query(alias="entityId", max_length=64)] = None,
    asset_role: Annotated[AssetRole | None, Query(alias="assetRole")] = None,
    vlm_status: Annotated[VlmStatus | None, Query(alias="vlmStatus")] = None,
    tag: Annotated[str | None, Query(max_length=80)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 24,
) -> AssetListResponse:
    """List visual assets inside a single game with pagination and facet counts."""
    return await _get_asset_service(request).list_assets(
        game_id,
        entity_id=entity_id,
        asset_role=asset_role,
        vlm_status=vlm_status,
        tag=tag,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{asset_id}",
    response_model=AssetDetailResponse,
    summary="获取单张素材的完整元信息与多对多实体关联",
)
async def get_asset(
    game_id: str,
    asset_id: str,
    request: Request,
) -> AssetDetailResponse:
    """Fetch a single asset's full details and entity bindings."""
    return await _get_asset_service(request).get_asset(game_id, asset_id)


@router.patch(
    "/{asset_id}",
    response_model=AssetDetailResponse,
    summary="更新单张素材的文件名、标签或画面描述（vlmCaption）",
)
async def update_asset(
    game_id: str,
    asset_id: str,
    payload: AssetUpdateRequest,
    request: Request,
) -> AssetDetailResponse:
    """Update mutable metadata on a single asset."""
    return await _get_asset_service(request).update_asset(game_id, asset_id, payload)


@router.delete(
    "/{asset_id}",
    response_model=DeleteResultResponse,
    summary="删除单张素材并清理磁盘文件及封面引用",
)
async def delete_asset(
    game_id: str,
    asset_id: str,
    request: Request,
) -> DeleteResultResponse:
    """Delete an asset, remove its disk files, and clear dangling cover references."""
    return await _get_asset_service(request).delete_asset(game_id, asset_id)


@router.put(
    "/{asset_id}/entities",
    response_model=AssetDetailResponse,
    summary="整体维护单张素材的多对多实体绑定与用途标签",
)
async def replace_asset_entities(
    game_id: str,
    asset_id: str,
    payload: AssetEntitiesPutRequest,
    request: Request,
) -> AssetDetailResponse:
    """Replace the entity bindings list for a single asset."""
    return await _get_asset_service(request).replace_asset_entities(game_id, asset_id, payload)


@router.get(
    "/{asset_id}/file",
    summary="获取素材原始无损图片二进制流",
)
async def get_asset_file(
    game_id: str,
    asset_id: str,
    request: Request,
) -> Response:
    """Stream the original lossless image binary for gallery lightbox and downstream clients."""
    target = await _get_asset_service(request).resolve_asset_binary(
        game_id,
        asset_id,
        thumb=False,
    )
    headers = {
        "ETag": target.etag,
        "Cache-Control": "public, max-age=31536000, immutable",
        "Content-Disposition": _build_inline_content_disposition(target.original_name),
    }
    if request.headers.get("if-none-match") == target.etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return FileResponse(
        path=target.path,
        media_type=target.media_type,
        headers=headers,
    )


@router.get(
    "/{asset_id}/thumb",
    summary="获取素材 400px 自适应 WebP 缩略图二进制流",
)
async def get_asset_thumb(
    game_id: str,
    asset_id: str,
    request: Request,
) -> Response:
    """Stream the 400px WebP thumbnail for fast gallery rendering."""
    target = await _get_asset_service(request).resolve_asset_binary(
        game_id,
        asset_id,
        thumb=True,
    )
    headers = {
        "ETag": target.etag,
        "Cache-Control": "public, max-age=31536000, immutable",
    }
    if request.headers.get("if-none-match") == target.etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return FileResponse(
        path=target.path,
        media_type=target.media_type,
        headers=headers,
    )
