"""Pydantic schemas for per-game entities and entity relations endpoints."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EntityType = Literal["character", "scene", "prop", "faction", "concept"]
RelationDirection = Literal["outgoing", "incoming"]
AssetRole = Literal[
    "default_portrait",
    "three_view",
    "battle_damaged",
    "expression",
    "scene_ref",
    "prop_ref",
    "cg_screenshot",
    "other",
]
VlmStatus = Literal["none", "queued", "running", "done", "error"]

ENTITY_TYPES: tuple[EntityType, ...] = (
    "character",
    "scene",
    "prop",
    "faction",
    "concept",
)

UUID_LOWER_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

MAX_ALIASES_COUNT = 50
MAX_ALIAS_LENGTH = 120
MAX_EXTRA_KEYS = 100
MAX_EXTRA_BYTES = 32 * 1024


def _normalize_aliases(values: list[str]) -> list[str]:
    if len(values) > MAX_ALIASES_COUNT:
        raise ValueError(f"别名数量不能超过 {MAX_ALIASES_COUNT} 个")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in values:
        cleaned = item.strip()
        if not cleaned:
            continue
        if len(cleaned) > MAX_ALIAS_LENGTH:
            raise ValueError(f"单条别名长度不能超过 {MAX_ALIAS_LENGTH} 个字符")
        dedupe_key = cleaned.casefold()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        normalized.append(cleaned)
    return normalized


def _normalize_extra(value: dict[str, Any]) -> dict[str, Any]:
    if len(value) > MAX_EXTRA_KEYS:
        raise ValueError(f"扩展属性键数量不能超过 {MAX_EXTRA_KEYS} 个")
    cleaned_map: dict[str, Any] = {}
    for raw_key, raw_val in value.items():
        if not isinstance(raw_key, str):
            raise ValueError("扩展属性键名必须为字符串")
        key = raw_key.strip()
        if not key:
            raise ValueError("扩展属性键名不能为空")
        if len(key) > 80:
            raise ValueError("扩展属性键名最多 80 个字符")
        cleaned_map[key] = raw_val.strip() if isinstance(raw_val, str) else raw_val
    try:
        serialized = json.dumps(cleaned_map, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"扩展属性必须为合法 JSON 对象：{exc}") from exc
    if len(serialized.encode("utf-8")) > MAX_EXTRA_BYTES:
        raise ValueError("扩展属性总大小不能超过 32KB")
    return cleaned_map


def _normalize_optional_uuid(value: str | None, field_label: str) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not UUID_LOWER_RE.fullmatch(cleaned):
        raise ValueError(f"{field_label} 必须为标准小写 UUID")
    return cleaned


class EntityCreateRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/entities."""

    model_config = ConfigDict(extra="forbid")

    type: EntityType
    name: str = Field(..., min_length=1, max_length=120)
    aliases: list[str] = Field(default_factory=list)
    faction: str = Field(default="", max_length=120)
    summary: str = Field(default="", max_length=4000)
    personalitySpeech: str = Field(default="", max_length=4000)
    visualAnchor: str = Field(default="", max_length=4000)
    extra: dict[str, Any] = Field(default_factory=dict)
    coverAssetId: str | None = Field(default=None, max_length=64)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("实体名称不能为空")
        return cleaned

    @field_validator("aliases")
    @classmethod
    def _validate_aliases(cls, value: list[str]) -> list[str]:
        return _normalize_aliases(value)

    @field_validator("faction", "summary", "personalitySpeech", "visualAnchor")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("extra")
    @classmethod
    def _validate_extra(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _normalize_extra(value)

    @field_validator("coverAssetId")
    @classmethod
    def _validate_cover_asset_id(cls, value: str | None) -> str | None:
        return _normalize_optional_uuid(value, "coverAssetId")


class EntityUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/games/{gameId}/entities/{entityId}."""

    model_config = ConfigDict(extra="forbid")

    type: EntityType | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    aliases: list[str] | None = None
    faction: str | None = Field(default=None, max_length=120)
    summary: str | None = Field(default=None, max_length=4000)
    personalitySpeech: str | None = Field(default=None, max_length=4000)
    visualAnchor: str | None = Field(default=None, max_length=4000)
    extra: dict[str, Any] | None = None
    coverAssetId: str | None = Field(default=None, max_length=64)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("实体名称不能为空")
        return cleaned

    @field_validator("aliases")
    @classmethod
    def _validate_aliases(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_aliases(value)

    @field_validator("faction", "summary", "personalitySpeech", "visualAnchor")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("extra")
    @classmethod
    def _validate_extra(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return _normalize_extra(value)

    @field_validator("coverAssetId")
    @classmethod
    def _validate_cover_asset_id(cls, value: str | None) -> str | None:
        return _normalize_optional_uuid(value, "coverAssetId")

    @model_validator(mode="after")
    def _reject_null_for_non_nullable_fields(self) -> EntityUpdateRequest:
        non_nullable = (
            "type",
            "name",
            "aliases",
            "faction",
            "summary",
            "personalitySpeech",
            "visualAnchor",
            "extra",
        )
        for field_name in non_nullable:
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不允许为 null")
        return self


class RelationCreateRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/relations."""

    model_config = ConfigDict(extra="forbid")

    sourceEntityId: str = Field(..., min_length=1, max_length=64)
    targetEntityId: str = Field(..., min_length=1, max_length=64)
    relationType: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=1000)
    stage: str = Field(default="", max_length=120)

    @field_validator("sourceEntityId", "targetEntityId")
    @classmethod
    def _strip_ids(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("关联实体 ID 不能为空")
        return cleaned

    @field_validator("relationType")
    @classmethod
    def _validate_relation_type(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("关系类型不能为空")
        return cleaned

    @field_validator("description", "stage")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


class EntitySummaryResponse(BaseModel):
    """Compact entity reference embedded in relation records."""

    id: str
    type: EntityType
    name: str
    faction: str = ""
    coverAssetId: str | None = None
    coverThumbUrl: str | None = None


class EntityRelationResponse(BaseModel):
    """Directed relation between two entities inside the same game."""

    id: str
    sourceEntityId: str
    targetEntityId: str
    relationType: str
    description: str
    stage: str
    createdAt: str
    sourceEntity: EntitySummaryResponse
    targetEntity: EntitySummaryResponse


class EntityRelationDetailItem(EntityRelationResponse):
    """Relation enriched with perspective relative to a queried entity."""

    direction: RelationDirection
    otherEntity: EntitySummaryResponse


class EntityBoundAssetItem(BaseModel):
    """Asset bound to an entity via asset_entities (ready for Task 5 DAM)."""

    assetId: str
    originalName: str
    mimeType: str
    width: int
    height: int
    assetRole: AssetRole
    note: str
    sortOrder: int
    tags: list[str]
    vlmCaption: str
    vlmStatus: VlmStatus
    thumbUrl: str
    fileUrl: str
    createdAt: str


class EntityListItemResponse(BaseModel):
    """Entity card data returned by GET /api/v1/games/{gameId}/entities."""

    id: str
    type: EntityType
    name: str
    aliases: list[str]
    faction: str
    summary: str
    personalitySpeech: str
    visualAnchor: str
    extra: dict[str, Any]
    coverAssetId: str | None = None
    effectiveCoverAssetId: str | None = None
    coverThumbUrl: str | None = None
    assetCount: int = 0
    relationCount: int = 0
    createdAt: str
    updatedAt: str


class EntityListResponse(BaseModel):
    """Response wrapper for GET /api/v1/games/{gameId}/entities."""

    items: list[EntityListItemResponse]
    total: int
    typeCounts: dict[EntityType, int]
    factions: list[str]
    factionSuggestions: list[str]


class EntityDetailResponse(EntityListItemResponse):
    """Full entity card with directed relations and bound visual assets."""

    relations: list[EntityRelationDetailItem]
    assets: list[EntityBoundAssetItem]
