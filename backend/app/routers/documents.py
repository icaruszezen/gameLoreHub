"""Per-game knowledge documents and chunks REST endpoints."""

from __future__ import annotations

import json
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Body, File, Form, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import ValidationError

from app.errors import BadRequestError
from app.schemas.documents import (
    ChunkCreateRequest,
    ChunkDeleteResponse,
    ChunkListResponse,
    ChunkMutationResponse,
    ChunkUpdateRequest,
    DocumentCategory,
    DocumentDetailResponse,
    DocumentListResponse,
    DocumentReparseRequest,
    DocumentReparseResponse,
    DocumentStatus,
    DocumentUpdateRequest,
    DocumentUploadManifestItem,
    DocumentUploadResponse,
    JsonMappingInput,
)
from app.schemas.games import DeleteResultResponse
from app.services.chunking import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_MIN_CHUNK_SIZE,
)
from app.services.document_service import DocumentService

router = APIRouter(prefix="/api/v1/games/{game_id}", tags=["documents"])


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


def _parse_document_manifest(
    raw_manifest: str | None,
) -> list[DocumentUploadManifestItem] | dict[str, DocumentUploadManifestItem] | None:
    if raw_manifest is None:
        return None
    cleaned = raw_manifest.strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise BadRequestError(
            "manifest 参数不是合法的 JSON 字符串",
            code="INVALID_MANIFEST",
        ) from exc

    if isinstance(parsed, dict) and "items" in parsed and isinstance(parsed["items"], list):
        parsed = parsed["items"]

    if isinstance(parsed, list):
        items: list[DocumentUploadManifestItem] = []
        for idx, entry in enumerate(parsed):
            if not isinstance(entry, dict):
                raise BadRequestError(
                    f"manifest 第 {idx + 1} 项必须为 JSON 对象",
                    code="INVALID_MANIFEST",
                )
            try:
                items.append(DocumentUploadManifestItem.model_validate(entry))
            except ValidationError as exc:
                raise BadRequestError(
                    f"manifest 第 {idx + 1} 项校验失败",
                    code="INVALID_MANIFEST",
                    details=exc.errors(),
                ) from exc
        return items

    if isinstance(parsed, dict):
        mapping: dict[str, DocumentUploadManifestItem] = {}
        for key, entry in parsed.items():
            if not isinstance(entry, dict):
                raise BadRequestError(
                    f"manifest 键「{key}」对应的值必须为 JSON 对象",
                    code="INVALID_MANIFEST",
                )
            try:
                mapping[str(key)] = DocumentUploadManifestItem.model_validate(entry)
            except ValidationError as exc:
                raise BadRequestError(
                    f"manifest 键「{key}」校验失败",
                    code="INVALID_MANIFEST",
                    details=exc.errors(),
                ) from exc
        return mapping

    raise BadRequestError(
        "manifest 必须为 JSON 数组或以文件名为键的 JSON 对象",
        code="INVALID_MANIFEST",
    )


def _build_attachment_content_disposition(filename: str) -> str:
    download_name = filename.replace("/", "_").replace("\\", "_")
    safe_ascii = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in {'"', "\\", ";"} else "_"
        for ch in download_name
    ).strip() or "document"
    encoded = quote(download_name, safe="")
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded}"


@router.post(
    "/documents/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_200_OK,
    summary="批量上传知识文档（MD/TXT/PDF/DOCX/JSON，SHA-256 去重，触发异步解析切片与索引）",
)
async def upload_documents(
    game_id: str,
    request: Request,
    files: Annotated[list[UploadFile], File(description="待导入的一个或多个知识文档文件")],
    category: Annotated[DocumentCategory, Form()] = "worldview",
    folder_path: Annotated[str, Form(alias="folderPath")] = "",
    extract_folder_from_path: Annotated[bool, Form(alias="extractFolderFromPath")] = False,
    manifest: Annotated[str | None, Form()] = None,
    json_mapping: Annotated[str | None, Form(alias="jsonMapping")] = None,
    chunk_size: Annotated[int, Form(alias="chunkSize")] = DEFAULT_CHUNK_SIZE,
    chunk_overlap: Annotated[int, Form(alias="chunkOverlap")] = DEFAULT_CHUNK_OVERLAP,
    min_chunk_size: Annotated[int, Form(alias="minChunkSize")] = DEFAULT_MIN_CHUNK_SIZE,
) -> DocumentUploadResponse:
    """Upload one or more lore documents and launch a per-game doc_ingest background job."""
    parsed_mapping = _parse_json_mapping(json_mapping)
    parsed_manifest = _parse_document_manifest(manifest)
    return await _get_document_service(request).upload_documents(
        game_id,
        files=files,
        category=category,
        folder_path=folder_path,
        extract_folder_from_path=extract_folder_from_path,
        manifest=parsed_manifest,
        json_mapping=parsed_mapping,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        min_chunk_size=min_chunk_size,
    )


@router.get(
    "/documents",
    response_model=DocumentListResponse,
    summary="分页查询单游戏知识文档列表（含目录层级树、分类/状态统计与切片向量覆盖度）",
)
async def list_documents(
    game_id: str,
    request: Request,
    category: Annotated[DocumentCategory | None, Query()] = None,
    doc_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    folder_path: Annotated[
        str | None,
        Query(
            alias="folderPath",
            max_length=300,
            description="按目录层级路径筛选，留空字符串配合 recursive=false 仅查根目录",
        ),
    ] = None,
    recursive: Annotated[
        bool,
        Query(description="当指定 folderPath 时，true 包含子目录文档，false 仅返回该目录直属文档"),
    ] = True,
    q: Annotated[
        str | None,
        Query(
            max_length=200,
            description=(
                "仅按文档标题（title）、原文件名（sourceFilename）与目录路径（folderPath）"
                "模糊筛选；如需检索正文切片或语义问答，请调用 "
                "POST /api/v1/games/{gameId}/search（mode='lore'）"
            ),
        ),
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=500)] = 50,
) -> DocumentListResponse:
    """List documents inside a single game's isolated knowledge.db."""
    return await _get_document_service(request).list_documents(
        game_id,
        category=category,
        status=doc_status,
        q=q,
        folder_path=folder_path,
        recursive=recursive,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/documents/{doc_id}",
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
    "/documents/{doc_id}",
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
    "/documents/{doc_id}",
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
    "/documents/{doc_id}/raw",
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


@router.post(
    "/documents/{doc_id}/reparse",
    response_model=DocumentReparseResponse,
    summary="重新解析单篇文档（默认保护手工精修切片，存在时返回 409，需显式覆盖）",
)
async def reparse_document(
    game_id: str,
    doc_id: str,
    request: Request,
    payload: Annotated[DocumentReparseRequest | None, Body()] = None,
) -> DocumentReparseResponse:
    """Reparse an existing document from rawDocs with manual-edit overwrite guard."""
    effective_payload = payload if payload is not None else DocumentReparseRequest()
    return await _get_document_service(request).reparse_document(
        game_id,
        doc_id,
        effective_payload,
    )


@router.get(
    "/documents/{doc_id}/chunks",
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


@router.post(
    "/documents/{doc_id}/chunks",
    response_model=ChunkMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="手动新增单条知识切片（支持文末追加或指定切片后方插入，并增量同步 FTS5 与向量索引）",
)
async def create_document_chunk(
    game_id: str,
    doc_id: str,
    payload: ChunkCreateRequest,
    request: Request,
) -> ChunkMutationResponse:
    """Manually add a chunk to a document, mark is_manual_edited=1, and sync FTS5/vec."""
    return await _get_document_service(request).create_chunk(game_id, doc_id, payload)


@router.patch(
    "/chunks/{chunk_id}",
    response_model=ChunkMutationResponse,
    summary=(
        "精修单条知识切片（正文/标题变更时置 is_manual_edited=1 并增量同步索引；"
        "仅改关联实体不误置手工标记）"
    ),
)
async def update_chunk(
    game_id: str,
    chunk_id: str,
    payload: ChunkUpdateRequest,
    request: Request,
) -> ChunkMutationResponse:
    """Edit a single chunk and incrementally refresh its FTS5 and vector index rows."""
    return await _get_document_service(request).update_chunk(game_id, chunk_id, payload)


@router.delete(
    "/chunks/{chunk_id}",
    response_model=ChunkDeleteResponse,
    summary="删除单条知识切片并同步清理 FTS5/向量索引及重排顺序",
)
async def delete_chunk(
    game_id: str,
    chunk_id: str,
    request: Request,
) -> ChunkDeleteResponse:
    """Delete a single chunk and clean up its FTS5 and sqlite-vec entries."""
    return await _get_document_service(request).delete_chunk(game_id, chunk_id)
