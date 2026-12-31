"""Pydantic schemas for per-game knowledge documents and chunks endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.assets import VectorSyncResponse
from app.schemas.entities import UUID_LOWER_RE
from app.schemas.folders import FolderTreeNodeResponse, normalize_folder_path
from app.schemas.games import DeleteResultResponse, IndexStatus
from app.schemas.jobs import JobResponse
from app.services.chunking import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_MIN_CHUNK_SIZE,
)
from app.services.document_parser import DocumentFormat, JsonFieldMapping

DocumentCategory = Literal[
    "worldview",
    "main_story",
    "side_quest",
    "dialogue",
    "wiki",
    "other",
]
DocumentStatus = Literal["pending", "indexing", "ready", "error"]
ChunkEmbeddingStatus = Literal["pending", "ready", "error"]
DocumentUploadItemStatus = Literal["queued", "duplicate", "failed"]

DOCUMENT_CATEGORIES: tuple[DocumentCategory, ...] = (
    "worldview",
    "main_story",
    "side_quest",
    "dialogue",
    "wiki",
    "other",
)

DOCUMENT_STATUSES: tuple[DocumentStatus, ...] = (
    "pending",
    "indexing",
    "ready",
    "error",
)


def _normalize_optional_field_path(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


class JsonMappingInput(BaseModel):
    """Optional JSON field mapping payload accepted by POST /documents/upload."""

    model_config = ConfigDict(extra="forbid")

    itemsPath: str | None = Field(default=None, max_length=200)
    titleField: str | None = Field(default=None, max_length=200)
    contentField: str | None = Field(default=None, max_length=200)
    headingField: str | None = Field(default=None, max_length=200)
    extraFields: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("itemsPath", "titleField", "contentField", "headingField")
    @classmethod
    def _clean_path(cls, value: str | None) -> str | None:
        return _normalize_optional_field_path(value)

    @field_validator("extraFields")
    @classmethod
    def _clean_extra_fields(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in values:
            part = item.strip()
            if not part or part in seen:
                continue
            if len(part) > 200:
                raise ValueError("附加字段路径长度不能超过 200 个字符")
            seen.add(part)
            cleaned.append(part)
        return cleaned

    def to_parser_mapping(self) -> JsonFieldMapping:
        return JsonFieldMapping(
            items_path=self.itemsPath,
            title_field=self.titleField,
            content_field=self.contentField,
            heading_field=self.headingField,
            extra_fields=tuple(self.extraFields),
        )


class DocumentUploadManifestItem(BaseModel):
    """Optional per-file metadata override entry in POST /documents/upload manifest."""

    model_config = ConfigDict(extra="forbid")

    filename: str | None = Field(default=None, max_length=255)
    title: str | None = Field(default=None, min_length=1, max_length=255)
    folderPath: str | None = Field(default=None, max_length=300)
    category: DocumentCategory | None = None

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("文档标题不能为空")
        return cleaned

    @field_validator("folderPath")
    @classmethod
    def _clean_folder_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_folder_path(value)


class DocumentUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/games/{gameId}/documents/{docId}."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=255)
    category: DocumentCategory | None = None
    folderPath: str | None = Field(default=None, max_length=300)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("文档标题不能为空")
        return cleaned

    @field_validator("folderPath")
    @classmethod
    def _clean_folder_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_folder_path(value)

    @model_validator(mode="after")
    def _reject_null_for_non_nullable_fields(self) -> DocumentUpdateRequest:
        for field_name in ("title", "category", "folderPath"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不允许为 null")
        return self


class DocumentItemResponse(BaseModel):
    """Single knowledge document summary metadata."""

    id: str
    title: str
    category: DocumentCategory
    sourceFilename: str
    sourceFormat: DocumentFormat
    rawPath: str
    folderPath: str = ""
    contentSha256: str = ""
    refUri: str = ""
    fileSize: int = 0
    chunkCount: int = 0
    manualEditedCount: int = 0
    status: DocumentStatus
    errorMessage: str | None = None
    rawUrl: str
    createdAt: str
    updatedAt: str


class DocumentDetailResponse(DocumentItemResponse):
    """Document detail including readable original/extracted text preview and headings."""

    originalText: str = ""
    rawJsonText: str | None = None
    originalTextTruncated: bool = False
    originalTextTotalLength: int = 0
    headingPaths: list[str] = Field(default_factory=list)


class DocumentListResponse(BaseModel):
    """Response wrapper for GET /api/v1/games/{gameId}/documents."""

    items: list[DocumentItemResponse]
    total: int
    totalAll: int
    page: int = 1
    pageSize: int = 50
    categoryCounts: dict[DocumentCategory, int]
    statusCounts: dict[DocumentStatus, int]
    folderCounts: dict[str, int] = Field(default_factory=dict)
    folders: list[FolderTreeNodeResponse] = Field(default_factory=list)
    searchScope: list[str] = Field(
        default_factory=lambda: ["title", "sourceFilename", "folderPath"]
    )
    searchHint: str | None = None
    indexedChunkCount: int = 0
    totalChunkCount: int = 0
    pendingChunkCount: int = 0
    errorChunkCount: int = 0
    indexStatus: IndexStatus = "uninitialized"
    embeddingModel: str | None = None
    embeddingDim: int | None = None
    globalEmbeddingDim: int | None = None


class DocumentReparseRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/documents/{docId}/reparse."""

    model_config = ConfigDict(extra="forbid")

    overwriteManual: bool = False
    chunkSize: int = Field(default=DEFAULT_CHUNK_SIZE, ge=200, le=4000)
    chunkOverlap: int = Field(default=DEFAULT_CHUNK_OVERLAP, ge=0, le=2000)
    minChunkSize: int = Field(default=DEFAULT_MIN_CHUNK_SIZE, ge=0, le=2000)
    jsonMapping: JsonMappingInput | None = None


class DocumentReparseResponse(BaseModel):
    """Response for POST /api/v1/games/{gameId}/documents/{docId}/reparse."""

    documentId: str
    jobId: str
    job: JobResponse
    overwroteManualCount: int = 0


class DocumentUploadItemResult(BaseModel):
    """Per-file acceptance, deduplication, or validation failure from POST /documents/upload."""

    filename: str
    status: DocumentUploadItemStatus
    duplicate: bool = False
    documentId: str | None = None
    sourceFormat: DocumentFormat | None = None
    message: str
    errorCode: str | None = None
    document: DocumentItemResponse | None = None


class DocumentUploadResponse(BaseModel):
    """Batch response for POST /api/v1/games/{gameId}/documents/upload."""

    items: list[DocumentUploadItemResult]
    totalCount: int
    queuedCount: int
    duplicateCount: int = 0
    failedCount: int
    jobId: str | None = None
    job: JobResponse | None = None


class ChunkItemResponse(BaseModel):
    """Single knowledge chunk belonging to a document."""

    id: str
    documentId: str
    seqIndex: int
    headingPath: str
    content: str
    charCount: int
    tokenEstimate: int
    linkedEntityIds: list[str] = Field(default_factory=list)
    referencedAssetIds: list[str] = Field(default_factory=list)
    isManualEdited: bool = False
    embeddingStatus: ChunkEmbeddingStatus
    updatedAt: str


MAX_CHUNK_CONTENT_LENGTH = 20_000
MAX_CHUNK_LINKED_ENTITIES = 50


def _normalize_linked_entity_ids(values: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in values:
        cleaned = raw.strip()
        if not cleaned:
            continue
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError(f"linkedEntityIds 包含非法的 UUID：{raw}")
        if cleaned in seen:
            continue
        seen.add(cleaned)
        normalized.append(cleaned)
        if len(normalized) > MAX_CHUNK_LINKED_ENTITIES:
            raise ValueError(f"单条切片最多关联 {MAX_CHUNK_LINKED_ENTITIES} 个实体")
    return normalized


class ChunkCreateRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/documents/{docId}/chunks."""

    model_config = ConfigDict(extra="forbid")

    headingPath: str = Field(default="", max_length=500)
    content: str = Field(..., min_length=1, max_length=MAX_CHUNK_CONTENT_LENGTH)
    linkedEntityIds: list[str] = Field(default_factory=list)
    afterChunkId: str | None = Field(default=None, max_length=64)

    @field_validator("headingPath")
    @classmethod
    def _clean_heading_path(cls, value: str) -> str:
        return value.strip()

    @field_validator("content")
    @classmethod
    def _clean_content(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("切片正文内容不能为空")
        return cleaned

    @field_validator("linkedEntityIds")
    @classmethod
    def _clean_linked_entities(cls, values: list[str]) -> list[str]:
        return _normalize_linked_entity_ids(values)

    @field_validator("afterChunkId")
    @classmethod
    def _clean_after_chunk_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError("afterChunkId 必须为标准小写 UUID")
        return cleaned


class ChunkUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/games/{gameId}/chunks/{chunkId}."""

    model_config = ConfigDict(extra="forbid")

    headingPath: str | None = Field(default=None, max_length=500)
    content: str | None = Field(default=None, min_length=1, max_length=MAX_CHUNK_CONTENT_LENGTH)
    linkedEntityIds: list[str] | None = None

    @field_validator("headingPath")
    @classmethod
    def _clean_heading_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip()

    @field_validator("content")
    @classmethod
    def _clean_content(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("切片正文内容不能为空")
        return cleaned

    @field_validator("linkedEntityIds")
    @classmethod
    def _clean_linked_entities(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return _normalize_linked_entity_ids(values)

    @model_validator(mode="after")
    def _reject_null_and_empty_patch(self) -> ChunkUpdateRequest:
        for field_name in ("headingPath", "content", "linkedEntityIds"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不允许为 null")
        if not self.model_fields_set:
            raise ValueError("请至少提供一个需要更新的切片字段")
        return self


class ChunkMutationResponse(ChunkItemResponse):
    """Single chunk returned after manual creation or edit, including vector sync status."""

    vectorSync: VectorSyncResponse | None = None


class ChunkDeleteResponse(DeleteResultResponse):
    """Response for DELETE /api/v1/games/{gameId}/chunks/{chunkId}."""

    documentId: str
    chunkCount: int
    manualEditedCount: int


class ChunkListResponse(BaseModel):
    """Paginated response wrapper for GET /api/v1/games/{gameId}/documents/{docId}/chunks."""

    documentId: str
    items: list[ChunkItemResponse]
    total: int
    page: int
    pageSize: int
    totalAll: int
    manualEditedCount: int
    availableHeadingPaths: list[str] = Field(default_factory=list)
