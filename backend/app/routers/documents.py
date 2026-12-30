"""Per-game knowledge documents and chunks REST endpoints."""

from __future__ import annotations

import json
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import ValidationError

from app.errors import BadRequestError
from app.schemas.documents import (
    ChunkListResponse,
    DocumentCategory,
    DocumentDetailResponse,
    DocumentListResponse,
    DocumentStatus,
    DocumentUpdateRequest,
    DocumentUploadResponse,
    JsonMappingInput,
)
from app.schemas.games import DeleteResultResponse
from app.services.chunking import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE
from app.services.document_service import DocumentService

router = APIRouter(prefix="/api/v1/games/{game_id}/documents", tags=["documents"])


def _get_document_service(request: Request) -> DocumentService:
    return request.app.state.document_service


def _parse_json_mapping(raw_mapping: str | None) -> JsonMappingInput | None:
    if raw_mapping is None:
        return None
    cleaned = raw_mapping.strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise BadRequestError(
            "jsonMapping 参数不是合法的 JSON 字符串",
            code="INVALID_JSON_MAPPING",
        ) from exc
    if not isinstance(parsed, dict):
        raise BadRequestError("jsonMapping 必须为 JSON 对象", code="INVALID_JSON_MAPPING")
    try:
        return JsonMappingInput.model_validate(parsed)
    except ValidationError as exc:
        raise BadRequestError(
            "jsonMapping 字段映射参数校验失败",
            code="INVALID_JSON_MAPPING",
            details=exc.errors(),
        ) from exc


def _build_attachment_content_disposition(filename: str) -> str:
    safe_ascii = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in {'"', "\\", ";"} else "_"
        for ch in filename
    ).strip() or "document"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded}"


@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_200_OK,
    summary="批量上传知识文档（MD/TXT/PDF/DOCX/JSON，支持 JSON 字段映射，触发异步解析切片任务）",
)
async def upload_documents(
    game_id: str,
    request: Request,
    files: Annotated[list[UploadFile], File(description="待导入的一个或多个知识文档文件")],
    category: Annotated[DocumentCategory, Form()] = "worldview",
    json_mapping: Annotated[str | None, Form(alias="jsonMapping")] = None,
    chunk_size: Annotated[int, Form(alias="chunkSize")] = DEFAULT_CHUNK_SIZE,
    chunk_overlap: Annotated[int, Form(alias="chunkOverlap")] = DEFAULT_CHUNK_OVERLAP,
) -> DocumentUploadResponse:
    """Upload one or more lore documents and launch a per-game doc_ingest background job."""
    parsed_mapping = _parse_json_mapping(json_mapping)
    return await _get_document_service(request).upload_documents(
        game_id,
        files=files,
        category=category,
        json_mapping=parsed_mapping,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )


@router.get(
    "",
    response_model=DocumentListResponse,
    summary="查询单游戏知识文档列表（支持分类、状态与关键词筛选）",
)
async def list_documents(
    game_id: str,
    request: Request,
    category: Annotated[DocumentCategory | None, Query()] = None,
    doc_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> DocumentListResponse:
    """List documents inside a single game's isolated knowledge.db."""
    return await _get_document_service(request).list_documents(
        game_id,
        category=category,
        status=doc_status,
        q=q,
    )


@router.get(
    "/{doc_id}",
    response_model=DocumentDetailResponse,
    summary="获取单篇文档详情、原文/提取文本预览与标题层级列表",
)
async def get_document(
    game_id: str,
    doc_id: str,
    request: Request,
) -> DocumentDetailResponse:
    """Fetch a single document's metadata and normalized original text preview."""
    return await _get_document_service(request).get_document(game_id, doc_id)


@router.patch(
    "/{doc_id}",
    response_model=DocumentDetailResponse,
    summary="更新单篇文档标题或分类",
)
async def update_document(
    game_id: str,
    doc_id: str,
    payload: DocumentUpdateRequest,
    request: Request,
) -> DocumentDetailResponse:
    """Update a document's title and/or category."""
    return await _get_document_service(request).update_document(game_id, doc_id, payload)


@router.delete(
    "/{doc_id}",
    response_model=DeleteResultResponse,
    summary="删除单篇文档、级联清理切片及 rawDocs 磁盘备份",
)
async def delete_document(
    game_id: str,
    doc_id: str,
    request: Request,
) -> DeleteResultResponse:
    """Delete a document and its chunks and on-disk raw backup files."""
    return await _get_document_service(request).delete_document(game_id, doc_id)


@router.get(
    "/{doc_id}/raw",
    summary="下载原始上传文档文件（rawDocs 备份）",
)
async def download_raw_document(
    game_id: str,
    doc_id: str,
    request: Request,
) -> FileResponse:
    """Stream the untouched raw document backup from data/games/<gameId>/rawDocs/."""
    target = await _get_document_service(request).resolve_raw_document_file(game_id, doc_id)
    headers = {
        "Content-Disposition": _build_attachment_content_disposition(target.source_filename),
    }
    return FileResponse(
        path=target.path,
        media_type=target.media_type,
        headers=headers,
    )


@router.get(
    "/{doc_id}/chunks",
    response_model=ChunkListResponse,
    summary="分页查询单篇文档的知识切片列表（支持页内关键词与 headingPath 筛选）",
)
async def list_document_chunks(
    game_id: str,
    doc_id: str,
    request: Request,
    q: Annotated[str | None, Query(max_length=200)] = None,
    heading_path: Annotated[str | None, Query(alias="headingPath", max_length=400)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 30,
) -> ChunkListResponse:
    """Return paginated ordered chunks belonging to one document."""
    return await _get_document_service(request).list_document_chunks(
        game_id,
        doc_id,
        q=q,
        heading_path=heading_path,
        page=page,
        page_size=page_size,
    )
