"""Pydantic schemas for unified per-game search (POST /api/v1/games/{gameId}/search)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.assets import AssetItemResponse, normalize_tags
from app.schemas.entities import UUID_LOWER_RE, AssetRole, VlmStatus
from app.schemas.games import IndexStatus

SearchMode = Literal["all", "lore", "entities", "assets"]
DocumentCategory = Literal[
    "worldview",
    "main_story",
    "side_quest",
    "dialogue",
    "wiki",
    "other",
]


class SearchRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/search."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=1000)
    mode: SearchMode = "all"
    topK: int = Field(default=12, ge=1, le=100)
    category: DocumentCategory | None = None
    documentId: str | None = Field(default=None, max_length=64)
    entityId: str | None = Field(default=None, max_length=64)
    assetRole: AssetRole | None = None
    tags: list[str] = Field(default_factory=list)
    vlmStatus: VlmStatus | None = None
    useRerank: bool | None = None

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("检索关键词或描述不能为空")
        return cleaned

    @field_validator("documentId")
    @classmethod
    def _validate_document_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError("documentId 必须为标准小写 UUID")
        return cleaned

    @field_validator("entityId")
    @classmethod
    def _validate_entity_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if cleaned != "unassigned" and not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError("entityId 必须为标准小写 UUID 或 unassigned")
        return cleaned

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str]) -> list[str]:
        return normalize_tags(value)


class LoreSearchHitResponse(BaseModel):
    """Single lore chunk hit from Chinese FTS5 + sqlite-vec RRF hybrid RAG (+ optional Rerank)."""

    chunkId: str
    documentId: str
    documentTitle: str
    documentCategory: DocumentCategory
    seqIndex: int
    headingPath: str
    content: str
    charCount: int
    tokenEstimate: int
    linkedEntityIds: list[str] = Field(default_factory=list)
    isManualEdited: bool = False
    score: float
    rrfScore: float
    rerankScore: float | None = None
    vectorRank: int | None = None
    vectorScore: float | None = None
    vectorDistance: float | None = None
    ftsRank: int | None = None
    ftsScore: float | None = None
    matchedTerms: list[str] = Field(default_factory=list)


class AssetSearchHitResponse(BaseModel):
    """Single semantic image search hit with cosine similarity score."""

    asset: AssetItemResponse
    score: float
    distance: float


class SearchMetaResponse(BaseModel):
    """Diagnostic and index-state metadata returned alongside search results."""

    usedRerank: bool = False
    embeddingMismatch: bool = False
    indexStatus: IndexStatus = "uninitialized"
    embeddingModel: str | None = None
    embeddingDim: int | None = None
    globalEmbeddingDim: int | None = None
    indexedAssetCount: int = 0
    totalAssetCount: int = 0
    indexedChunkCount: int = 0
    totalChunkCount: int = 0
    usedVector: bool = False
    usedFts: bool = False
    degradedToFts: bool = False
    warning: str | None = None


class SearchResponse(BaseModel):
    """Unified per-game search response matching agents/apiAndMcpContract.md."""

    query: str
    mode: SearchMode
    lore: list[LoreSearchHitResponse] = Field(default_factory=list)
    entities: list[dict[str, Any]] = Field(default_factory=list)
    assets: list[AssetSearchHitResponse] = Field(default_factory=list)
    meta: SearchMetaResponse
