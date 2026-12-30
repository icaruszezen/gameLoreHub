"""Pydantic schemas for per-game knowledge documents and chunks endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.jobs import JobResponse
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
DocumentUploadItemStatus = Literal["queued", "failed"]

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


class DocumentUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/games/{gameId}/documents/{docId}."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=255)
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

    @model_validator(mode="after")
    def _reject_null_for_non_nullable_fields(self) -> DocumentUpdateRequest:
        for field_name in ("title", "category"):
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
    categoryCounts: dict[DocumentCategory, int]
    statusCounts: dict[DocumentStatus, int]


class DocumentUploadItemResult(BaseModel):
    """Per-file acceptance or validation-failure result from POST /documents/upload."""

    filename: str
    status: DocumentUploadItemStatus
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
    isManualEdited: bool = False
    embeddingStatus: ChunkEmbeddingStatus
    updatedAt: str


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
