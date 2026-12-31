"""Pydantic schemas for unified per-game search (POST /api/v1/games/{gameId}/search)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.assets import AssetItemResponse, normalize_tags
from app.schemas.documents import ChunkEmbeddingStatus
from app.schemas.entities import (
    UUID_LOWER_RE,
    AssetRole,
    EntityBoundAssetItem,
    EntityListItemResponse,
    EntityRelationDetailItem,
    EntityType,
    VlmStatus,
)
from app.schemas.games import IndexMismatchReason, IndexStatus
from app.schemas.settings import EmbeddingProtocol

SearchMode = Literal["all", "lore", "entities", "assets"]
DocumentCategory = Literal[
    "worldview",
    "main_story",
    "side_quest",
    "dialogue",
    "wiki",
    "other",
]
EntityMatchSource = Literal[
    "name",
    "alias",
    "faction",
    "visual_anchor",
    "summary",
    "personality_speech",
    "extra",
    "relation",
    "lore_link",
    "asset_link",
    "filter_focus",
]
AssetMatchMode = Literal["vector", "lexical"]


class SearchRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/search."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=1000)
    mode: SearchMode = "all"
    topK: int = Field(default=12, ge=1, le=100)
    category: DocumentCategory | None = None
    documentId: str | None = Field(default=None, max_length=64)
    entityId: str | None = Field(default=None, max_length=64)
    entityType: EntityType | None = None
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
    referencedAssetIds: list[str] = Field(default_factory=list)
    isManualEdited: bool = False
    embeddingStatus: ChunkEmbeddingStatus = "pending"
    updatedAt: str = ""
    score: float
    rrfScore: float
    rerankScore: float | None = None
    vectorRank: int | None = None
    vectorScore: float | None = None
    vectorDistance: float | None = None
    ftsRank: int | None = None
    ftsScore: float | None = None
    matchedTerms: list[str] = Field(default_factory=list)


class EntitySearchHitResponse(BaseModel):
    """Single entity card hit with relation summary, bound asset thumbnails, and match signals."""

    entity: EntityListItemResponse
    score: float
    matchSources: list[EntityMatchSource] = Field(default_factory=list)
    matchedTerms: list[str] = Field(default_factory=list)
    relations: list[EntityRelationDetailItem] = Field(default_factory=list)
    assets: list[EntityBoundAssetItem] = Field(default_factory=list)


class AssetSearchHitResponse(BaseModel):
    """Single image search hit from semantic vector search or non-silent lexical fallback."""

    asset: AssetItemResponse
    score: float
    distance: float
    rerankScore: float | None = None
    matchMode: AssetMatchMode = "vector"
    matchedTerms: list[str] = Field(default_factory=list)


class SearchMetaResponse(BaseModel):
    """Diagnostic and index-state metadata returned alongside search results."""

    usedRerank: bool = False
    usedAssetRerank: bool = False
    embeddingMismatch: bool = False
    indexStatus: IndexStatus = "uninitialized"
    indexMismatchReason: IndexMismatchReason | None = None
    embeddingModel: str | None = None
    embeddingProtocol: EmbeddingProtocol | None = None
    embeddingDim: int | None = None
    globalEmbeddingDim: int | None = None
    globalEmbeddingModel: str | None = None
    globalEmbeddingProtocol: EmbeddingProtocol | None = None
    indexedAssetCount: int = 0
    totalAssetCount: int = 0
    indexedChunkCount: int = 0
    totalChunkCount: int = 0
    totalEntityCount: int = 0
    usedVector: bool = False
    usedFts: bool = False
    degradedToFts: bool = False
    usedAssetVector: bool = False
    assetsDegradedToLexical: bool = False
    loreWarning: str | None = None
    assetWarning: str | None = None
    warning: str | None = None


class SearchResponse(BaseModel):
    """Unified per-game search response matching agents/apiAndMcpContract.md."""

    query: str
    mode: SearchMode
    lore: list[LoreSearchHitResponse] = Field(default_factory=list)
    entities: list[EntitySearchHitResponse] = Field(default_factory=list)
    assets: list[AssetSearchHitResponse] = Field(default_factory=list)
    meta: SearchMetaResponse
