"""Pydantic schemas for per-game visual assets (DAM) endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.entities import (
    UUID_LOWER_RE,
    AssetRole,
    EntitySummaryResponse,
    VlmCaptionSource,
    VlmStatus,
)
from app.schemas.games import IndexStatus
from app.schemas.jobs import JobResponse

ASSET_ROLES: tuple[AssetRole, ...] = (
    "default_portrait",
    "three_view",
    "battle_damaged",
    "expression",
    "scene_ref",
    "prop_ref",
    "cg_screenshot",
    "other",
)

VLM_STATUSES: tuple[VlmStatus, ...] = (
    "none",
    "queued",
    "running",
    "done",
    "error",
)

MAX_TAGS_COUNT = 50
MAX_TAG_LENGTH = 60
MAX_BATCH_ASSET_IDS = 200
UploadItemStatus = Literal["created", "duplicate", "failed"]
VectorSyncStatus = Literal["synced", "skipped", "unconfigured", "dim_mismatch", "error"]
EditableCaptionSource = Literal["manual", "imported", "vlm"]


class VectorSyncResponse(BaseModel):
    """Non-silent status of incremental assets_vec vector synchronization after a mutation."""

    status: VectorSyncStatus
    message: str | None = None
    code: str | None = None
    indexedCount: int = 0
    skippedCount: int = 0


def normalize_tags(values: list[str]) -> list[str]:
    """Strip, deduplicate (case-insensitively), and validate tag strings."""
    normalized: list[str] = []
    seen: set[str] = set()
    for item in values:
        cleaned = item.strip()
        if not cleaned:
            continue
        if len(cleaned) > MAX_TAG_LENGTH:
            raise ValueError(f"单个标签长度不能超过 {MAX_TAG_LENGTH} 个字符")
        dedupe_key = cleaned.casefold()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        normalized.append(cleaned)
    if len(normalized) > MAX_TAGS_COUNT:
        raise ValueError(f"标签数量不能超过 {MAX_TAGS_COUNT} 个")
    return normalized


def normalize_uuid_list(values: list[str], *, field_label: str) -> list[str]:
    """Validate and deduplicate a non-empty list of lowercase UUIDs."""
    if not values:
        raise ValueError(f"{field_label} 不能为空")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in values:
        cleaned = item.strip()
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError(f"{field_label} 包含非法的 UUID：{item}")
        if cleaned in seen:
            continue
        seen.add(cleaned)
        normalized.append(cleaned)
    if not normalized:
        raise ValueError(f"{field_label} 不能为空")
    if len(normalized) > MAX_BATCH_ASSET_IDS:
        raise ValueError(f"单次批量操作最多支持 {MAX_BATCH_ASSET_IDS} 项")
    return normalized


class AssetEntityBindingInput(BaseModel):
    """Single (entityId, assetRole) binding item for PUT /assets/{assetId}/entities."""

    model_config = ConfigDict(extra="forbid")

    entityId: str = Field(..., min_length=1, max_length=64)
    assetRole: AssetRole = "other"
    note: str = Field(default="", max_length=500)
    sortOrder: int = Field(default=0, ge=0, le=10000)

    @field_validator("entityId")
    @classmethod
    def _validate_entity_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError("entityId 必须为标准小写 UUID")
        return cleaned

    @field_validator("note")
    @classmethod
    def _strip_note(cls, value: str) -> str:
        return value.strip()


class AssetEntitiesPutRequest(BaseModel):
    """Request body for PUT /api/v1/games/{gameId}/assets/{assetId}/entities."""

    model_config = ConfigDict(extra="forbid")

    bindings: list[AssetEntityBindingInput] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _ensure_unique_entity_role_pairs(self) -> AssetEntitiesPutRequest:
        seen: set[tuple[str, AssetRole]] = set()
        for item in self.bindings:
            key = (item.entityId, item.assetRole)
            if key in seen:
                raise ValueError(
                    f"存在重复的实体用途绑定：entityId={item.entityId}, assetRole={item.assetRole}"
                )
            seen.add(key)
        return self


class AssetUploadManifestItem(BaseModel):
    """Optional per-file metadata entry supplied via `manifest` on POST /assets/upload."""

    model_config = ConfigDict(extra="forbid")

    filename: str | None = Field(default=None, max_length=512)
    originalName: str | None = Field(default=None, min_length=1, max_length=255)
    entityId: str | None = Field(default=None, max_length=64)
    assetRole: AssetRole | None = None
    note: str | None = Field(default=None, max_length=500)
    bindings: list[AssetEntityBindingInput] | None = Field(default=None, max_length=100)
    tags: list[str] | None = None
    vlmCaption: str | None = Field(default=None, max_length=4000)
    captionSource: EditableCaptionSource | None = None
    setAsEntityCover: bool = False

    @field_validator("filename")
    @classmethod
    def _strip_filename(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("originalName")
    @classmethod
    def _validate_original_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("素材文件名不能为空")
        return cleaned

    @field_validator("entityId")
    @classmethod
    def _validate_entity_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError("entityId 必须为标准小写 UUID")
        return cleaned

    @field_validator("note", "vlmCaption")
    @classmethod
    def _strip_optional_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return normalize_tags(value)

    @model_validator(mode="after")
    def _ensure_unique_bindings(self) -> AssetUploadManifestItem:
        if self.bindings:
            seen: set[tuple[str, AssetRole]] = set()
            for item in self.bindings:
                key = (item.entityId, item.assetRole)
                if key in seen:
                    raise ValueError(
                        f"manifest bindings 存在重复绑定：entityId={item.entityId}, "
                        f"assetRole={item.assetRole}"
                    )
                seen.add(key)
        return self


class AssetUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/games/{gameId}/assets/{assetId}."""

    model_config = ConfigDict(extra="forbid")

    originalName: str | None = Field(default=None, min_length=1, max_length=255)
    tags: list[str] | None = None
    vlmCaption: str | None = Field(default=None, max_length=4000)
    captionSource: EditableCaptionSource | None = None

    @field_validator("originalName")
    @classmethod
    def _validate_original_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("素材文件名不能为空")
        return cleaned

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return normalize_tags(value)

    @field_validator("vlmCaption")
    @classmethod
    def _strip_vlm_caption(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def _reject_null_for_non_nullable_fields(self) -> AssetUpdateRequest:
        for field_name in ("originalName", "tags", "vlmCaption"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不允许为 null")
        return self


class AssetBatchEntitiesRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/assets/batch-entities."""

    model_config = ConfigDict(extra="forbid")

    assetIds: list[str] = Field(..., min_length=1)
    entityId: str = Field(..., min_length=1, max_length=64)
    assetRole: AssetRole = "other"
    note: str = Field(default="", max_length=500)

    @field_validator("assetIds")
    @classmethod
    def _validate_asset_ids(cls, value: list[str]) -> list[str]:
        return normalize_uuid_list(value, field_label="assetIds")

    @field_validator("entityId")
    @classmethod
    def _validate_entity_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError("entityId 必须为标准小写 UUID")
        return cleaned

    @field_validator("note")
    @classmethod
    def _strip_note(cls, value: str) -> str:
        return value.strip()


class AssetBatchTagsRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/assets/batch-tags."""

    model_config = ConfigDict(extra="forbid")

    assetIds: list[str] = Field(..., min_length=1)
    addTags: list[str] = Field(default_factory=list)
    removeTags: list[str] = Field(default_factory=list)

    @field_validator("assetIds")
    @classmethod
    def _validate_asset_ids(cls, value: list[str]) -> list[str]:
        return normalize_uuid_list(value, field_label="assetIds")

    @field_validator("addTags", "removeTags")
    @classmethod
    def _validate_tag_lists(cls, value: list[str]) -> list[str]:
        return normalize_tags(value)

    @model_validator(mode="after")
    def _require_at_least_one_operation(self) -> AssetBatchTagsRequest:
        if not self.addTags and not self.removeTags:
            raise ValueError("addTags 与 removeTags 至少需要提供一项")
        return self


class AssetBatchDeleteRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/assets/batch-delete."""

    model_config = ConfigDict(extra="forbid")

    assetIds: list[str] = Field(..., min_length=1)

    @field_validator("assetIds")
    @classmethod
    def _validate_asset_ids(cls, value: list[str]) -> list[str]:
        return normalize_uuid_list(value, field_label="assetIds")


class AssetEntityBindingResponse(BaseModel):
    """Single entity binding attached to an asset."""

    entityId: str
    assetRole: AssetRole
    note: str
    sortOrder: int
    createdAt: str
    isEntityCover: bool = False
    entity: EntitySummaryResponse


class AssetItemResponse(BaseModel):
    """Visual asset metadata, URLs, cover flags, and bound entities."""

    id: str
    originalName: str
    storageName: str
    thumbName: str
    mimeType: str
    fileSize: int
    width: int
    height: int
    sha256: str
    tags: list[str]
    vlmCaption: str
    vlmCaptionSource: VlmCaptionSource = "none"
    vlmStatus: VlmStatus
    vlmError: str | None = None
    thumbUrl: str
    fileUrl: str
    refUri: str = ""
    isGameCover: bool = False
    coverEntityIds: list[str] = Field(default_factory=list)
    entities: list[AssetEntityBindingResponse] = Field(default_factory=list)
    createdAt: str
    updatedAt: str


class AssetDetailResponse(AssetItemResponse):
    """Full visual asset detail response."""

    vectorSync: VectorSyncResponse | None = None


class AssetListResponse(BaseModel):
    """Paginated response wrapper for GET /api/v1/games/{gameId}/assets."""

    items: list[AssetItemResponse]
    total: int
    page: int
    pageSize: int
    totalAll: int
    unassignedCount: int
    vlmStatusCounts: dict[VlmStatus, int]
    availableTags: list[str]
    indexedAssetCount: int = 0
    indexableAssetCount: int = 0
    indexStatus: IndexStatus = "uninitialized"
    embeddingDim: int | None = None
    globalEmbeddingDim: int | None = None


class AssetUploadItemResult(BaseModel):
    """Per-file processing outcome returned by POST /assets/upload."""

    filename: str
    status: UploadItemStatus
    duplicate: bool = False
    bindingAdded: bool = False
    message: str
    errorCode: str | None = None
    asset: AssetDetailResponse | None = None


class AssetUploadResponse(BaseModel):
    """Aggregate response for POST /api/v1/games/{gameId}/assets/upload."""

    items: list[AssetUploadItemResult]
    totalCount: int
    createdCount: int
    duplicateCount: int
    failedCount: int
    vlmJobId: str | None = None
    vlmJob: JobResponse | None = None
    vlmWarning: str | None = None
    vectorSync: VectorSyncResponse | None = None


class AssetBatchEntitiesResponse(BaseModel):
    """Response for POST /api/v1/games/{gameId}/assets/batch-entities."""

    updatedCount: int
    addedBindingCount: int
    skippedCount: int
    missingAssetIds: list[str] = Field(default_factory=list)
    vectorSync: VectorSyncResponse | None = None


class AssetBatchTagsResponse(BaseModel):
    """Response for POST /api/v1/games/{gameId}/assets/batch-tags."""

    updatedCount: int
    missingAssetIds: list[str] = Field(default_factory=list)
    vectorSync: VectorSyncResponse | None = None


class AssetBatchDeleteResponse(BaseModel):
    """Response for POST /api/v1/games/{gameId}/assets/batch-delete."""

    deletedCount: int
    deletedIds: list[str] = Field(default_factory=list)
    missingAssetIds: list[str] = Field(default_factory=list)
