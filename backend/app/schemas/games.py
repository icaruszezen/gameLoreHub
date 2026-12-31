"""Pydantic schemas for game project CRUD endpoints."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.settings import EmbeddingProtocol

IndexStatus = Literal["ready", "uninitialized", "dim_mismatch", "missing"]
IndexMismatchReason = Literal["dim", "model", "protocol"]

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


def normalize_optional_slug(value: str | None) -> str | None:
    """Validate and normalize an optional human-readable slug."""
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if not SLUG_RE.fullmatch(cleaned):
        raise ValueError(
            "slug 仅允许小写英文字母、数字与连字符(-)，长度 1~64 且不能以连字符开头或结尾"
        )
    return cleaned


class GameCreateRequest(BaseModel):
    """Request body for POST /api/v1/games."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    slug: str | None = None
    description: str = Field(default="", max_length=2000)
    artStyleAnchor: str = Field(default="", max_length=2000)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("游戏名称不能为空")
        return cleaned

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        return normalize_optional_slug(value)

    @field_validator("description", "artStyleAnchor")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


class GameUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/games/{gameId}."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = None
    description: str | None = Field(default=None, max_length=2000)
    artStyleAnchor: str | None = Field(default=None, max_length=2000)
    coverAssetId: str | None = Field(default=None, max_length=64)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("游戏名称不能为空")
        return cleaned

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        return normalize_optional_slug(value)

    @field_validator("description", "artStyleAnchor")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("coverAssetId")
    @classmethod
    def _normalize_cover_asset_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _reject_null_for_non_nullable_fields(self) -> GameUpdateRequest:
        for field_name in ("name", "description", "artStyleAnchor"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不允许为 null")
        return self


class GameStatsResponse(BaseModel):
    """Summary counts and vector index status for a single game."""

    entityCount: int = 0
    documentCount: int = 0
    chunkCount: int = 0
    assetCount: int = 0
    storageReady: bool = True
    indexStatus: IndexStatus = "uninitialized"
    indexMismatchReason: IndexMismatchReason | None = None
    embeddingModel: str | None = None
    embeddingProtocol: EmbeddingProtocol | None = None
    embeddingDim: int | None = None
    globalEmbeddingDim: int | None = None
    globalEmbeddingModel: str | None = None
    globalEmbeddingProtocol: EmbeddingProtocol | None = None


class GameResponse(BaseModel):
    """Full game project metadata plus per-game knowledge base stats."""

    id: str
    slug: str | None = None
    name: str
    description: str
    artStyleAnchor: str
    coverAssetId: str | None = None
    createdAt: str
    updatedAt: str
    stats: GameStatsResponse


class GameListResponse(BaseModel):
    """Response wrapper for GET /api/v1/games."""

    items: list[GameResponse]
    total: int


class DeleteResultResponse(BaseModel):
    """Standard confirmation body for DELETE endpoints."""

    deleted: bool = True
    id: str
