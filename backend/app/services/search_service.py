"""Unified per-game search service across Lore RAG, Entities + Relations, and Visual Assets."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import Any

import sqlite_vec

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.errors import AppError, ConflictError, NotFoundError
from app.schemas.assets import AssetItemResponse
from app.schemas.entities import (
    AssetRole,
    EntityBoundAssetItem,
    EntityListItemResponse,
    EntityRelationDetailItem,
    EntitySummaryResponse,
    EntityType,
    VlmStatus,
)
from app.schemas.games import IndexMismatchReason, IndexStatus
from app.schemas.search import (
    AssetSearchHitResponse,
    EntityMatchSource,
    EntitySearchHitResponse,
    LoreSearchHitResponse,
    SearchMetaResponse,
    SearchRequest,
    SearchResponse,
)
from app.schemas.settings import EmbeddingProtocol
from app.services.asset_vector_service import (
    MAX_KNN_CANDIDATES,
    UNASSIGNED_ENTITY_FILTER,
    AssetEntityEmbeddingPart,
    AssetVectorService,
    build_asset_embedding_text,
    rank_filtered_vectors_exact_sync,
    read_asset_vector_coverage_sync,
)
from app.services.image_processing import (
    encode_image_data_uri,
    get_or_create_multimodal_jpeg,
    multimodal_cache_filename,
)
from app.services.lore_vector_service import (
    ChunkVectorCoverage,
    read_chunk_vector_coverage_sync,
)
from app.services.model_client import (
    ASSET_ROLE_ZH_LABELS,
    ModelClientService,
    ModelNotConfiguredError,
    MultimodalRerankDocument,
)
from app.services.reference_protocol import (
    ReferenceResolveRequest,
    ReferenceResolveResponse,
    build_ref_uri,
    extract_gamelore_references,
    resolve_gamelore_references_sync,
)
from app.services.settings_service import RawModelsConfig, SettingsService
from app.services.text_segmentation import (
    build_chunk_index_text,
    build_fts_match_queries,
    extract_search_terms,
    find_matched_terms,
    load_game_lexicon_terms_sync,
)

logger = logging.getLogger("gamelorehub.search_service")

RRF_K = 60
RERANK_CANDIDATE_LIMIT = 20
ASSET_RERANK_CANDIDATE_LIMIT = 12
ASSET_RERANK_MAX_CANDIDATES = 16
LORE_FUSION_MIN_CANDIDATES = 40
MAX_LORE_CANDIDATES = 120
MAX_ENTITY_RELATIONS_PREVIEW = 8
MAX_ENTITY_ASSETS_PREVIEW = 6
ENTITY_RERANK_PROPAGATION_MIN_SCORE = 0.12
ENTITY_VECTOR_PROPAGATION_MIN_SCORE = 0.35


def _combine_index_status(lore_status: IndexStatus, asset_status: IndexStatus) -> IndexStatus:
    """Combine lore and asset index status for mode='all' (mismatch > uninitialized > ready)."""
    if lore_status == "dim_mismatch" or asset_status == "dim_mismatch":
        return "dim_mismatch"
    if lore_status == "uninitialized" or asset_status == "uninitialized":
        return "uninitialized"
    return "ready"

# Priority ordering for displaying match source badges in entity search results.
_ENTITY_SOURCE_PRIORITY: dict[EntityMatchSource, int] = {
    "name": 0,
    "alias": 1,
    "faction": 2,
    "visual_anchor": 3,
    "summary": 4,
    "personality_speech": 5,
    "extra": 6,
    "relation": 7,
    "lore_link": 8,
    "asset_link": 9,
    "filter_focus": 10,
}


def _parse_json_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if isinstance(item, str) and item.strip()]


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _flatten_extra_text(extra: dict[str, Any]) -> str:
    if not extra:
        return ""
    parts: list[str] = []

    def _walk(val: Any) -> None:
        if val is None or isinstance(val, bool):
            return
        if isinstance(val, (str, int, float)):
            cleaned = str(val).strip()
            if cleaned:
                parts.append(cleaned)
        elif isinstance(val, list):
            for item in val:
                _walk(item)
        elif isinstance(val, dict):
            for k, v in val.items():
                key_str = str(k).strip()
                if key_str:
                    parts.append(key_str)
                _walk(v)

    _walk(extra)
    return " ".join(parts)


def _build_asset_thumb_url(game_id: str, asset_id: str | None) -> str | None:
    if not asset_id:
        return None
    return f"/api/v1/games/{game_id}/assets/{asset_id}/thumb"


def _build_asset_file_url(game_id: str, asset_id: str) -> str:
    return f"/api/v1/games/{game_id}/assets/{asset_id}/file"


def _term_coverage_score(text: str, terms: list[str]) -> float:
    """Compute weighted coverage of query terms found in `text` (0.0 .. 1.0)."""
    if not text or not terms:
        return 0.0
    lowered = text.casefold()
    total_weight = 0.0
    matched_weight = 0.0
    matched_count = 0
    for term in terms:
        # Longer tokens (proper nouns, 2+ CJK chars) carry higher discriminative weight.
        weight = float(min(len(term), 6))
        total_weight += weight
        if term in lowered:
            matched_weight += weight
            matched_count += 1
    if matched_count == 0 or total_weight <= 0.0:
        return 0.0
    return matched_weight / total_weight


def _score_identifier_text(
    candidate: str,
    *,
    q_lower: str,
    terms: list[str],
    exact_weight: float,
    reverse_weight: float,
    forward_weight: float,
    term_weight: float,
) -> float:
    """Score a short name/alias/faction field with forward & reverse containment + jieba terms."""
    cleaned = candidate.strip()
    if not cleaned:
        return 0.0
    cand_lower = cleaned.casefold()

    if cand_lower == q_lower:
        return exact_weight
    if len(cand_lower) >= 2 and cand_lower in q_lower:
        return reverse_weight
    if len(q_lower) >= 2 and q_lower in cand_lower:
        return forward_weight
    if len(cand_lower) == 1 and cand_lower in terms:
        return reverse_weight * 0.65

    cov = _term_coverage_score(cand_lower, terms)
    return term_weight * cov if cov > 0.0 else 0.0


def _score_long_text(
    text: str,
    *,
    q_lower: str,
    terms: list[str],
    phrase_weight: float,
    term_weight: float,
) -> float:
    """Score a descriptive text field (summary, visual_anchor, caption, relation desc)."""
    cleaned = text.strip()
    if not cleaned:
        return 0.0
    lowered = cleaned.casefold()
    score = 0.0
    if len(q_lower) >= 2 and q_lower in lowered:
        score = max(score, phrase_weight)
    cov = _term_coverage_score(lowered, terms)
    if cov > 0.0:
        score = max(score, term_weight * cov)
        if score == phrase_weight:
            score += term_weight * cov * 0.25
    return score


@dataclass(slots=True)
class _EntityFilterSpec:
    """Resolved entity filter terms used to scope lore chunks when entityId is selected."""

    entity_id: str
    match_tokens: tuple[str, ...]


@dataclass(slots=True)
class _FusedChunkCandidate:
    """Intermediate fused candidate before optional Rerank and response projection."""

    chunk_id: str
    document_id: str
    document_title: str
    document_category: Any
    seq_index: int
    heading_path: str
    content: str
    token_estimate: int
    linked_entity_ids: list[str]
    is_manual_edited: bool
    embedding_status: Any
    updated_at: str
    rrf_score: float
    display_score: float
    vector_rank: int | None
    vector_score: float | None
    vector_distance: float | None
    fts_rank: int | None
    fts_score: float | None
    rerank_score: float | None = None


@dataclass(slots=True)
class _LoreSearchOutcome:
    """Internal result of running the hybrid lore retrieval pipeline."""

    hits: list[LoreSearchHitResponse]
    coverage: ChunkVectorCoverage
    used_rerank: bool
    used_vector: bool
    used_fts: bool
    degraded_to_fts: bool
    embedding_mismatch: bool
    embedding_model: str | None
    embedding_dim: int | None
    warnings: list[str]


@dataclass(slots=True)
class AssetSearchFallbackOutcome:
    """Result of vector-first asset search with optional multimodal Rerank & lexical fallback."""

    hits: list[AssetSearchHitResponse]
    used_vector: bool
    used_rerank: bool
    degraded_to_lexical: bool
    embedding_mismatch: bool
    index_status: IndexStatus
    mismatch_reason: IndexMismatchReason | None
    embedding_model: str | None
    embedding_protocol: EmbeddingProtocol | None
    embedding_dim: int | None
    global_embedding_dim: int | None
    global_embedding_model: str | None
    global_embedding_protocol: EmbeddingProtocol | None
    indexed_asset_count: int
    total_asset_count: int
    warning: str | None


@dataclass(slots=True)
class _EntityScoreAcc:
    """Mutable score accumulator for a single entity during multi-stage search."""

    raw_score: float = 0.0
    direct_score: float = 0.0
    sources: set[EntityMatchSource] = field(default_factory=set)


class SearchService:
    """Orchestrates physically isolated per-game search across lore, entities, and assets."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        settings_service: SettingsService,
        model_client: ModelClientService,
        asset_vector_service: AssetVectorService,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._settings_service = settings_service
        self._model_client = model_client
        self._asset_vector_service = asset_vector_service

    async def _resolve_game_context(self, game_id: str) -> tuple[str, GameRecord, GameContext]:
        safe_id = validate_game_id(game_id)
        record = await self._global_db.get_game(safe_id)
        if record is None:
            raise NotFoundError(
                f"未找到游戏项目：{safe_id}",
                code="GAME_NOT_FOUND",
                details={"gameId": safe_id},
            )
        ctx = await self._context_manager.get_context(safe_id)
        return safe_id, record, ctx

    async def resolve_references(
        self,
        game_id: str,
        payload: ReferenceResolveRequest,
    ) -> ReferenceResolveResponse:
        """Resolve gamelore://asset|entity|document/<uuid> references within a single game."""
        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        return await ctx.run_read(
            lambda conn: resolve_gamelore_references_sync(
                conn,
                game_id=safe_game_id,
                text=payload.text,
                uris=payload.uris,
            )
        )

    async def search(self, game_id: str, request: SearchRequest) -> SearchResponse:
        """Execute unified per-game search strictly isolated to one game's knowledge.db."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        raw_models = await self._settings_service.get_raw_models_config()
        global_dim = raw_models.embedding.dimensions
        global_model = raw_models.embedding.model.strip() or None
        global_protocol: EmbeddingProtocol | None = (
            raw_models.embedding.protocol if global_model else None
        )
        focus_entity_id = (
            request.entityId
            if request.entityId and request.entityId != UNASSIGNED_ENTITY_FILTER
            else None
        )
        lexicon_terms = await ctx.run_read(load_game_lexicon_terms_sync)
        query_terms = extract_search_terms(request.query, extra_terms=lexicon_terms)

        # Assets-only mode: vector-first with non-silent lexical fallback when Embedding is
        # unconfigured/unindexed/unavailable, while still raising 409 on vector space mismatch.
        if request.mode == "assets":
            asset_outcome = await self._search_assets_with_fallback_ctx(
                safe_game_id=safe_game_id,
                game_record=game_record,
                ctx=ctx,
                request=request,
                query_terms=query_terms,
                raw_models=raw_models,
                warning_prefix="已",
                raise_on_dim_mismatch=True,
            )

            def _read_aux_for_assets(conn: sqlite3.Connection) -> tuple[ChunkVectorCoverage, int]:
                c_cov = read_chunk_vector_coverage_sync(
                    conn,
                    global_dim=global_dim,
                    global_model=global_model,
                    global_protocol=global_protocol,
                )
                e_cnt = int(conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0])
                return c_cov, e_cnt

            chunk_cov, total_entities = await ctx.run_read(_read_aux_for_assets)
            return SearchResponse(
                query=request.query,
                mode=request.mode,
                lore=[],
                entities=[],
                assets=asset_outcome.hits,
                meta=SearchMetaResponse(
                    usedRerank=asset_outcome.used_rerank,
                    usedAssetRerank=asset_outcome.used_rerank,
                    embeddingMismatch=asset_outcome.embedding_mismatch,
                    indexStatus=asset_outcome.index_status,
                    indexMismatchReason=asset_outcome.mismatch_reason,
                    embeddingModel=asset_outcome.embedding_model,
                    embeddingProtocol=asset_outcome.embedding_protocol,
                    embeddingDim=asset_outcome.embedding_dim,
                    globalEmbeddingDim=global_dim,
                    globalEmbeddingModel=global_model,
                    globalEmbeddingProtocol=global_protocol,
                    indexedAssetCount=asset_outcome.indexed_asset_count,
                    totalAssetCount=asset_outcome.total_asset_count,
                    indexedChunkCount=chunk_cov.indexed_chunk_count,
                    totalChunkCount=chunk_cov.total_chunk_count,
                    totalEntityCount=total_entities,
                    usedAssetVector=asset_outcome.used_vector,
                    assetsDegradedToLexical=asset_outcome.degraded_to_lexical,
                    assetWarning=asset_outcome.warning,
                    warning=asset_outcome.warning,
                ),
            )

        # Entities-only mode: zero Embedding calls, multi-field jieba + 1-hop relation web.
        if request.mode == "entities":
            def _run_entities_only(
                conn: sqlite3.Connection,
            ) -> tuple[
                list[EntitySearchHitResponse],
                ChunkVectorCoverage,
                int,
                int,
                int,
            ]:
                chunk_cov = read_chunk_vector_coverage_sync(
                    conn,
                    global_dim=global_dim,
                    global_model=global_model,
                    global_protocol=global_protocol,
                )
                asset_cov = read_asset_vector_coverage_sync(
                    conn,
                    global_dim=global_dim,
                    global_model=global_model,
                    global_protocol=global_protocol,
                )
                total_assets = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
                total_entities = int(conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0])
                entity_hits = self._search_entities_sync(
                    conn,
                    game_id=safe_game_id,
                    query=request.query,
                    query_terms=query_terms,
                    top_k=request.topK,
                    entity_type=request.entityType,
                    focus_entity_id=focus_entity_id,
                    lore_hits=[],
                    asset_hits=[],
                )
                return (
                    entity_hits,
                    chunk_cov,
                    asset_cov.indexed_asset_count,
                    total_assets,
                    total_entities,
                )

            (
                entity_hits,
                chunk_cov,
                indexed_assets,
                total_assets,
                total_entities,
            ) = await ctx.run_read(_run_entities_only)

            warning = (
                "当前游戏尚无实体卡片，请先在「实体库」中创建角色、场景或道具设定"
                if total_entities == 0
                else None
            )
            return SearchResponse(
                query=request.query,
                mode=request.mode,
                lore=[],
                entities=entity_hits,
                assets=[],
                meta=SearchMetaResponse(
                    usedRerank=False,
                    usedAssetRerank=False,
                    embeddingMismatch=(chunk_cov.index_status == "dim_mismatch"),
                    indexStatus=chunk_cov.index_status,
                    indexMismatchReason=chunk_cov.mismatch_reason,
                    embeddingModel=chunk_cov.embedding_model,
                    embeddingProtocol=chunk_cov.embedding_protocol,
                    embeddingDim=chunk_cov.embedding_dim,
                    globalEmbeddingDim=global_dim,
                    globalEmbeddingModel=global_model,
                    globalEmbeddingProtocol=global_protocol,
                    indexedAssetCount=indexed_assets,
                    totalAssetCount=total_assets,
                    indexedChunkCount=chunk_cov.indexed_chunk_count,
                    totalChunkCount=chunk_cov.total_chunk_count,
                    totalEntityCount=total_entities,
                    warning=warning,
                ),
            )

        # Resolve optional entityId focus filter for lore chunks (linked IDs or name/alias mention).
        entity_filter_spec: _EntityFilterSpec | None = None
        entity_filter_missing = False
        if focus_entity_id is not None:
            entity_filter_spec = await ctx.run_read(
                lambda conn: self._load_entity_filter_spec_sync(conn, focus_entity_id)
            )
            if entity_filter_spec is None:
                entity_filter_missing = True

        # 1 & 2. Run Lore RAG and (in mode == "all") Visual Asset search concurrently!
        if request.mode == "all":
            lore_outcome, asset_outcome = await asyncio.gather(
                self._search_lore(
                    ctx=ctx,
                    request=request,
                    raw_models=raw_models,
                    lexicon_terms=lexicon_terms,
                    entity_filter=entity_filter_spec,
                    entity_filter_missing=entity_filter_missing,
                ),
                self._search_assets_with_fallback_ctx(
                    safe_game_id=safe_game_id,
                    game_record=game_record,
                    ctx=ctx,
                    request=request,
                    query_terms=query_terms,
                    raw_models=raw_models,
                    warning_prefix="右栏已",
                ),
            )
            total_entities = await ctx.run_read(
                lambda conn: int(conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0])
            )
            indexed_assets = asset_outcome.indexed_asset_count
            total_assets = asset_outcome.total_asset_count
            asset_hits = asset_outcome.hits
            used_asset_vector = asset_outcome.used_vector
            used_asset_rerank = asset_outcome.used_rerank
            assets_degraded_to_lexical = asset_outcome.degraded_to_lexical
            asset_warning = asset_outcome.warning
            combined_index_status = _combine_index_status(
                lore_outcome.coverage.index_status,
                asset_outcome.index_status,
            )
            embedding_mismatch = (
                lore_outcome.embedding_mismatch or asset_outcome.embedding_mismatch
            )
            mismatch_reason = (
                lore_outcome.coverage.mismatch_reason or asset_outcome.mismatch_reason
            )
            effective_model = lore_outcome.embedding_model or asset_outcome.embedding_model
            effective_protocol = (
                lore_outcome.coverage.embedding_protocol or asset_outcome.embedding_protocol
            )
            effective_dim = (
                lore_outcome.embedding_dim
                if lore_outcome.embedding_dim is not None
                else asset_outcome.embedding_dim
            )
        else:
            lore_outcome = await self._search_lore(
                ctx=ctx,
                request=request,
                raw_models=raw_models,
                lexicon_terms=lexicon_terms,
                entity_filter=entity_filter_spec,
                entity_filter_missing=entity_filter_missing,
            )

            def _read_aux_counts(conn: sqlite3.Connection) -> tuple[int, int, int]:
                cov = read_asset_vector_coverage_sync(
                    conn,
                    global_dim=global_dim,
                    global_model=global_model,
                    global_protocol=global_protocol,
                )
                total_assets_cnt = int(
                    conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
                )
                total_entities_cnt = int(
                    conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
                )
                return cov.indexed_asset_count, total_assets_cnt, total_entities_cnt

            indexed_assets, total_assets, total_entities = await ctx.run_read(_read_aux_counts)
            asset_warning = None
            asset_hits = []
            used_asset_vector = False
            used_asset_rerank = False
            assets_degraded_to_lexical = False
            combined_index_status = lore_outcome.coverage.index_status
            embedding_mismatch = lore_outcome.embedding_mismatch
            mismatch_reason = lore_outcome.coverage.mismatch_reason
            effective_model = lore_outcome.embedding_model
            effective_protocol = lore_outcome.coverage.embedding_protocol
            effective_dim = lore_outcome.embedding_dim

        lore_warning = "；".join(dict.fromkeys(w for w in lore_outcome.warnings if w)) or None

        # 3. Run Entity + Relation Web search in mode == "all", enriched by lore & asset hits.
        entity_hits: list[EntitySearchHitResponse] = []
        if request.mode == "all":
            entity_hits = await ctx.run_read(
                lambda conn: self._search_entities_sync(
                    conn,
                    game_id=safe_game_id,
                    query=request.query,
                    query_terms=query_terms,
                    top_k=request.topK,
                    entity_type=request.entityType,
                    focus_entity_id=focus_entity_id,
                    lore_hits=lore_outcome.hits,
                    asset_hits=asset_hits,
                    lore_used_rerank=lore_outcome.used_rerank,
                    assets_used_rerank=used_asset_rerank,
                )
            )

        warnings: list[str] = []
        if lore_warning:
            warnings.append(lore_warning)
        if asset_warning and asset_warning not in warnings:
            warnings.append(asset_warning)
        combined_warning = "；".join(dict.fromkeys(warnings)) or None

        return SearchResponse(
            query=request.query,
            mode=request.mode,
            lore=lore_outcome.hits,
            entities=entity_hits,
            assets=asset_hits,
            meta=SearchMetaResponse(
                usedRerank=lore_outcome.used_rerank,
                usedAssetRerank=used_asset_rerank,
                embeddingMismatch=embedding_mismatch,
                indexStatus=combined_index_status,
                indexMismatchReason=mismatch_reason,
                embeddingModel=effective_model,
                embeddingProtocol=effective_protocol,
                embeddingDim=effective_dim,
                globalEmbeddingDim=global_dim,
                globalEmbeddingModel=global_model,
                globalEmbeddingProtocol=global_protocol,
                indexedAssetCount=indexed_assets,
                totalAssetCount=total_assets,
                indexedChunkCount=lore_outcome.coverage.indexed_chunk_count,
                totalChunkCount=lore_outcome.coverage.total_chunk_count,
                totalEntityCount=total_entities,
                usedVector=lore_outcome.used_vector,
                usedFts=lore_outcome.used_fts,
                degradedToFts=lore_outcome.degraded_to_fts,
                usedAssetVector=used_asset_vector,
                assetsDegradedToLexical=assets_degraded_to_lexical,
                loreWarning=lore_warning,
                assetWarning=asset_warning,
                warning=combined_warning,
            ),
        )

    # ------------------------------------------------------------------
    # Vector-first Visual Asset Search with Non-silent Lexical Fallback
    # ------------------------------------------------------------------

    async def search_assets_with_fallback(
        self,
        game_id: str,
        *,
        query: str,
        top_k: int = 8,
        entity_id: str | None = None,
        asset_role: AssetRole | None = None,
        tags: list[str] | None = None,
        vlm_status: VlmStatus | None = None,
        use_rerank: bool | None = None,
        warning_prefix: str = "已",
    ) -> AssetSearchFallbackOutcome:
        """Search visual assets via assets_vec first, with optional multimodal Rerank & fallback."""
        safe_game_id, game_record, ctx = await self._resolve_game_context(game_id)
        raw_models = await self._settings_service.get_raw_models_config()
        request = SearchRequest(
            query=query,
            mode="assets",
            topK=top_k,
            entityId=entity_id,
            assetRole=asset_role,
            tags=tags or [],
            vlmStatus=vlm_status,
            useRerank=use_rerank,
        )
        lexicon_terms = await ctx.run_read(load_game_lexicon_terms_sync)
        query_terms = extract_search_terms(request.query, extra_terms=lexicon_terms)
        return await self._search_assets_with_fallback_ctx(
            safe_game_id=safe_game_id,
            game_record=game_record,
            ctx=ctx,
            request=request,
            query_terms=query_terms,
            raw_models=raw_models,
            warning_prefix=warning_prefix,
        )

    async def _search_assets_with_fallback_ctx(
        self,
        *,
        safe_game_id: str,
        game_record: GameRecord,
        ctx: GameContext,
        request: SearchRequest,
        query_terms: list[str],
        raw_models: RawModelsConfig,
        warning_prefix: str,
        raise_on_dim_mismatch: bool = False,
    ) -> AssetSearchFallbackOutcome:
        global_dim = raw_models.embedding.dimensions
        global_model = raw_models.embedding.model.strip() or None
        global_protocol: EmbeddingProtocol | None = (
            raw_models.embedding.protocol if global_model else None
        )
        should_rerank_assets = raw_models.rerank.protocol == "vllm_multimodal" and (
            request.useRerank
            if request.useRerank is not None
            else raw_models.rerank.enabled
        )
        rerank_pool_limit = min(
            ASSET_RERANK_MAX_CANDIDATES,
            max(ASSET_RERANK_CANDIDATE_LIMIT, request.topK + 4),
        )
        fetch_top_k = max(request.topK, rerank_pool_limit) if should_rerank_assets else request.topK

        def _read_asset_state(conn: sqlite3.Connection) -> tuple[Any, int]:
            cov = read_asset_vector_coverage_sync(
                conn,
                global_dim=global_dim,
                global_model=global_model,
                global_protocol=global_protocol,
            )
            total_cnt = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
            return cov, total_cnt

        coverage, total_assets = await ctx.run_read(_read_asset_state)
        indexed_assets = coverage.indexed_asset_count
        index_status: IndexStatus = coverage.index_status
        mismatch_reason: IndexMismatchReason | None = coverage.mismatch_reason
        embedding_mismatch = coverage.index_status == "dim_mismatch"
        effective_model = coverage.embedding_model
        effective_protocol = coverage.embedding_protocol
        effective_dim = coverage.embedding_dim

        assets_req = request.model_copy(update={"mode": "assets", "topK": fetch_top_k})
        asset_hits: list[AssetSearchHitResponse] = []
        used_asset_vector = False
        used_asset_rerank = False
        assets_degraded_to_lexical = False
        asset_warnings: list[str] = []
        fallback_reason: str | None = None

        try:
            assets_res = await self._asset_vector_service.search(
                safe_game_id,
                assets_req,
                preloaded_coverage=coverage,
                preloaded_total_assets=total_assets,
            )
            indexed_assets = assets_res.meta.indexedAssetCount
            total_assets = assets_res.meta.totalAssetCount
            index_status = assets_res.meta.indexStatus
            if assets_res.meta.embeddingMismatch:
                embedding_mismatch = True
            if assets_res.meta.embeddingModel:
                effective_model = assets_res.meta.embeddingModel
            if assets_res.meta.embeddingDim is not None:
                effective_dim = assets_res.meta.embeddingDim

            if indexed_assets > 0:
                asset_hits = [
                    hit.model_copy(
                        update={
                            "matchMode": "vector",
                            "matchedTerms": find_matched_terms(
                                request.query,
                                query_terms,
                                " ".join(
                                    [
                                        hit.asset.vlmCaption,
                                        *hit.asset.tags,
                                        *(b.entity.name for b in hit.asset.entities),
                                        hit.asset.originalName,
                                    ]
                                ),
                            ),
                        }
                    )
                    for hit in assets_res.assets
                ]
                used_asset_vector = True
            elif total_assets > 0:
                fallback_reason = (
                    f"当前游戏视觉素材尚未写入语义向量索引，"
                    f"{warning_prefix}降级为画面描述/标签/关联实体文本匹配，"
                    "可点击「一键重建向量索引」启用语义搜图"
                )
            elif assets_res.meta.warning:
                asset_warnings.append(assets_res.meta.warning)
        except ConflictError as exc:
            if exc.code == "EMBEDDING_DIM_MISMATCH":
                if raise_on_dim_mismatch:
                    raise
                embedding_mismatch = True
                index_status = "dim_mismatch"
                if mismatch_reason is None and isinstance(exc.details, dict):
                    raw_reason = exc.details.get("reason")
                    if raw_reason in ("dim", "model", "protocol"):
                        mismatch_reason = raw_reason
                fallback_reason = (
                    f"{exc.message}；"
                    f"{warning_prefix}降级为画面描述/标签/关联实体文本匹配"
                )
            else:
                fallback_reason = (
                    f"视觉语义向量暂不可用（{exc.message}），"
                    f"{warning_prefix}降级为画面描述/标签/关联实体文本匹配"
                )
        except ModelNotConfiguredError:
            if total_assets > 0:
                fallback_reason = (
                    f"尚未配置 Embedding 向量模型，"
                    f"{warning_prefix}降级为画面描述/标签/关联实体文本匹配"
                )
            else:
                asset_warnings.append("尚未配置 Embedding 向量模型，且当前游戏尚无视觉素材")
        except AppError as exc:
            fallback_reason = (
                f"以文搜图语义调用失败（{exc.message}），"
                f"{warning_prefix}降级为画面描述/标签/关联实体文本匹配"
            )

        if fallback_reason is not None:
            assets_degraded_to_lexical = True
            asset_warnings.append(fallback_reason)
            if total_assets > 0:
                asset_hits = await ctx.run_read(
                    lambda conn: self._search_assets_lexical_sync(
                        conn,
                        game_id=safe_game_id,
                        game_record=game_record,
                        query=request.query,
                        query_terms=query_terms,
                        top_k=fetch_top_k,
                        entity_id=request.entityId,
                        asset_role=request.assetRole,
                        tags=request.tags,
                        vlm_status=request.vlmStatus,
                    )
                )

        # Optional multimodal Rerank on top visual asset candidates (Qwen3-VL-Reranker).
        # When request.topK exceeds rerank_pool_limit, preserve remaining vector/lexical tail
        # items so callers asking for topK=48/50 never lose results silently.
        if should_rerank_assets and asset_hits:
            rerank_pool = asset_hits[: min(len(asset_hits), rerank_pool_limit)]
            unreranked_tail = asset_hits[len(rerank_pool) :]
            try:
                mm_docs = await self._build_asset_rerank_documents(ctx, rerank_pool)
                rerank_res = await self._model_client.rerank_multimodal_documents(
                    query=request.query,
                    documents=mm_docs,
                    top_n=min(len(rerank_pool), request.topK),
                    task="assets",
                )
                reranked_hits: list[AssetSearchHitResponse] = []
                for rr_item in rerank_res.results:
                    cand = rerank_pool[rr_item.index]
                    rr_score = round(rr_item.score, 4)
                    reranked_hits.append(
                        cand.model_copy(
                            update={
                                "score": rr_score,
                                "rerankScore": rr_score,
                            }
                        )
                    )
                if reranked_hits:
                    combined_hits = reranked_hits
                    if len(combined_hits) < request.topK and unreranked_tail:
                        seen_ids = {h.asset.id for h in combined_hits}
                        for tail_hit in unreranked_tail:
                            if tail_hit.asset.id not in seen_ids:
                                combined_hits.append(tail_hit)
                                seen_ids.add(tail_hit.asset.id)
                                if len(combined_hits) >= request.topK:
                                    break
                    asset_hits = combined_hits[: request.topK]
                    used_asset_rerank = True
            except ModelNotConfiguredError as exc:
                asset_warnings.append(
                    f"已开启多模态 Rerank，但模型未完整配置（{exc.message}），"
                    "视觉素材已回退至原排序"
                )
                asset_hits = asset_hits[: request.topK]
            except AppError as exc:
                logger.warning("Multimodal asset rerank failed, falling back: %s", exc.message)
                asset_warnings.append(
                    f"视觉素材多模态 Rerank 重排失败（{exc.message}），已自动回退至原排序"
                )
                asset_hits = asset_hits[: request.topK]
            except Exception as exc:
                logger.exception("Unexpected error during multimodal asset rerank")
                asset_warnings.append(
                    f"视觉素材多模态 Rerank 重排异常（{exc}），已自动回退至原排序"
                )
                asset_hits = asset_hits[: request.topK]
        else:
            asset_hits = asset_hits[: request.topK]

        combined_asset_warning = "；".join(dict.fromkeys(w for w in asset_warnings if w)) or None
        return AssetSearchFallbackOutcome(
            hits=asset_hits,
            used_vector=used_asset_vector,
            used_rerank=used_asset_rerank,
            degraded_to_lexical=assets_degraded_to_lexical,
            embedding_mismatch=embedding_mismatch,
            index_status=index_status,
            mismatch_reason=mismatch_reason,
            embedding_model=effective_model,
            embedding_protocol=effective_protocol,
            embedding_dim=effective_dim,
            global_embedding_dim=global_dim,
            global_embedding_model=global_model,
            global_embedding_protocol=global_protocol,
            indexed_asset_count=indexed_assets,
            total_asset_count=total_assets,
            warning=combined_asset_warning,
        )

    @staticmethod
    async def _build_asset_rerank_documents(
        ctx: GameContext,
        candidates: list[AssetSearchHitResponse],
    ) -> list[MultimodalRerankDocument]:
        """Encode candidate asset images (via mmCache <=1024px JPEG) + full entity aliases."""
        entity_ids = list(
            dict.fromkeys(
                b.entityId
                for hit in candidates
                for b in hit.asset.entities
            )
        )
        aliases_by_entity: dict[str, tuple[str, ...]] = {}
        if entity_ids:
            def _load_aliases(conn: sqlite3.Connection) -> dict[str, tuple[str, ...]]:
                placeholders = ", ".join("?" for _ in entity_ids)
                rows = conn.execute(
                    f"SELECT id, aliases_json FROM entities WHERE id IN ({placeholders})",
                    entity_ids,
                ).fetchall()
                return {
                    str(r["id"]): tuple(_parse_json_str_list(r["aliases_json"]))
                    for r in rows
                }

            aliases_by_entity = await ctx.run_read(_load_aliases)

        sem = asyncio.Semaphore(8)

        async def _encode_one(hit: AssetSearchHitResponse) -> MultimodalRerankDocument:
            asset = hit.asset
            bindings = [
                AssetEntityEmbeddingPart(
                    entity_name=b.entity.name,
                    entity_aliases=aliases_by_entity.get(b.entityId, ()),
                    entity_type=b.entity.type,
                    asset_role=b.assetRole,
                    note=b.note,
                )
                for b in asset.entities
            ]
            meta_text = build_asset_embedding_text(
                vlm_caption=asset.vlmCaption,
                tags=asset.tags,
                bindings=bindings,
            )
            if not meta_text:
                meta_text = asset.originalName

            data_uri: str | None = None
            async with sem:
                try:
                    asset_path = ctx.resolve_subpath("assets", asset.storageName)
                    cache_path = ctx.resolve_subpath(
                        "mmCache",
                        multimodal_cache_filename(asset.id),
                    )
                    jpeg_bytes = await asyncio.to_thread(
                        get_or_create_multimodal_jpeg,
                        asset_path,
                        cache_path,
                    )
                    data_uri = encode_image_data_uri(jpeg_bytes, mime_type="image/jpeg")
                except Exception as exc:
                    logger.warning(
                        "Failed to encode image %s for multimodal rerank, falling back to text: %s",
                        asset.id,
                        exc,
                    )

            return MultimodalRerankDocument(
                text=meta_text or None,
                image_data_uri=data_uri,
            )

        return list(await asyncio.gather(*(_encode_one(hit) for hit in candidates)))

    # ------------------------------------------------------------------
    # Lore Hybrid RAG (FTS5 + sqlite-vec + RRF + Optional Rerank)
    # ------------------------------------------------------------------

    @staticmethod
    def _load_entity_filter_spec_sync(
        conn: sqlite3.Connection,
        entity_id: str,
    ) -> _EntityFilterSpec | None:
        row = conn.execute(
            "SELECT id, name, aliases_json FROM entities WHERE id = ?",
            (entity_id,),
        ).fetchone()
        if row is None:
            return None
        tokens: list[str] = []
        seen: set[str] = set()
        for raw in [str(row["name"]), *_parse_json_str_list(row["aliases_json"])]:
            cleaned = raw.strip().casefold()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                tokens.append(cleaned)
        return _EntityFilterSpec(entity_id=entity_id, match_tokens=tuple(tokens))

    @staticmethod
    def _chunk_matches_entity_filter(
        *,
        linked_entity_ids: list[str],
        heading_path: str,
        content: str,
        entity_filter: _EntityFilterSpec,
    ) -> bool:
        if entity_filter.entity_id in linked_entity_ids:
            return True
        if not entity_filter.match_tokens:
            return False
        haystack = build_chunk_index_text(heading_path, content).casefold()
        return any(token in haystack for token in entity_filter.match_tokens)

    async def _search_lore(
        self,
        *,
        ctx: GameContext,
        request: SearchRequest,
        raw_models: RawModelsConfig,
        lexicon_terms: tuple[str, ...],
        entity_filter: _EntityFilterSpec | None,
        entity_filter_missing: bool,
    ) -> _LoreSearchOutcome:
        global_dim = raw_models.embedding.dimensions
        global_model = raw_models.embedding.model.strip() or None
        global_protocol: EmbeddingProtocol | None = (
            raw_models.embedding.protocol if global_model else None
        )
        rerank_globally_enabled = raw_models.rerank.enabled
        embedding_configured = bool(
            raw_models.embedding.base_url.strip() and raw_models.embedding.model.strip()
        )
        coverage = await ctx.run_read(
            lambda conn: read_chunk_vector_coverage_sync(
                conn,
                global_dim=global_dim,
                global_model=global_model,
                global_protocol=global_protocol,
            )
        )
        warnings: list[str] = []
        embedding_mismatch = coverage.index_status == "dim_mismatch"
        used_vector = False
        used_fts = False
        degraded_to_fts = False
        effective_model = coverage.embedding_model
        effective_dim = coverage.embedding_dim

        if entity_filter_missing:
            return _LoreSearchOutcome(
                hits=[],
                coverage=coverage,
                used_rerank=False,
                used_vector=False,
                used_fts=False,
                degraded_to_fts=False,
                embedding_mismatch=embedding_mismatch,
                embedding_model=effective_model,
                embedding_dim=effective_dim,
                warnings=[],
            )

        if coverage.total_chunk_count == 0:
            return _LoreSearchOutcome(
                hits=[],
                coverage=coverage,
                used_rerank=False,
                used_vector=False,
                used_fts=False,
                degraded_to_fts=False,
                embedding_mismatch=embedding_mismatch,
                embedding_model=effective_model,
                embedding_dim=effective_dim,
                warnings=["当前游戏尚无知识切片，请先导入剧情或世界观文档"],
            )

        candidate_k = min(
            MAX_LORE_CANDIDATES,
            max(LORE_FUSION_MIN_CANDIDATES, request.topK * 4),
        )
        and_query, or_query, query_terms = build_fts_match_queries(
            request.query,
            extra_terms=lexicon_terms,
        )

        # 1. Chinese FTS5 BM25 keyword recall (always available even without Embedding).
        fts_hits: list[tuple[str, float]] = []
        if and_query is not None:
            fts_hits = await ctx.run_read(
                lambda conn: self._run_fts_recall_sync(
                    conn,
                    and_query=and_query,
                    or_query=or_query,
                    category=request.category,
                    document_id=request.documentId,
                    entity_filter=entity_filter,
                    limit=candidate_k,
                )
            )
            used_fts = True

        # 2. sqlite-vec semantic recall with explicit non-silent degradation to FTS5.
        vec_hits: list[tuple[str, float]] = []
        if coverage.index_status == "dim_mismatch":
            embedding_mismatch = True
            degraded_to_fts = True
            base_mismatch_msg = (
                coverage.mismatch_message
                or (
                    f"当前游戏向量索引维度（{coverage.embedding_dim}）与全局 Embedding 配置维度"
                    f"（{global_dim}）不一致"
                )
            )
            warnings.append(
                f"{base_mismatch_msg}，已降级为中文关键词（FTS5）检索"
            )
        elif not embedding_configured:
            degraded_to_fts = True
            warnings.append(
                "尚未配置 Embedding 向量模型，当前仅使用中文关键词（FTS5）检索"
            )
        elif coverage.indexed_chunk_count == 0:
            degraded_to_fts = True
            warnings.append(
                "当前游戏切片尚未写入语义向量索引，已降级为中文关键词（FTS5）检索，"
                "可点击「一键重建向量索引」补齐向量"
            )
        else:
            try:
                query_vec, emb_meta = await self._model_client.embed_text(
                    request.query,
                    is_query=True,
                    task="lore",
                )
                if (
                    coverage.embedding_dim is not None
                    and emb_meta.dimension != coverage.embedding_dim
                ):
                    embedding_mismatch = True
                    degraded_to_fts = True
                    warnings.append(
                        f"当前游戏向量索引维度为 {coverage.embedding_dim}，但模型实测输出为 "
                        f"{emb_meta.dimension} 维，已降级为中文关键词（FTS5）检索，"
                        "请点击「一键重建向量索引」"
                    )
                else:
                    effective_model = coverage.embedding_model or emb_meta.model
                    effective_dim = coverage.embedding_dim or emb_meta.dimension
                    query_blob = sqlite_vec.serialize_float32(query_vec)
                    knn_limit = min(coverage.indexed_chunk_count, candidate_k)
                    vec_hits = await ctx.run_read(
                        lambda conn: self._run_vec_recall_sync(
                            conn,
                            query_blob=query_blob,
                            query_vec=query_vec,
                            knn_limit=knn_limit,
                            category=request.category,
                            document_id=request.documentId,
                            entity_filter=entity_filter,
                            result_limit=candidate_k,
                        )
                    )
                    used_vector = True
            except AppError as exc:
                degraded_to_fts = True
                logger.warning("Lore vector recall degraded to FTS5: %s", exc.message)
                warnings.append(
                    f"语义向量检索暂不可用（{exc.message}），已降级为中文关键词（FTS5）检索"
                )
            except Exception as exc:
                degraded_to_fts = True
                logger.exception("Unexpected error during lore vector recall")
                warnings.append(
                    f"语义向量检索异常（{exc}），已降级为中文关键词（FTS5）检索"
                )

        # 3. RRF fusion (1 / (60 + rank)).
        fts_rank_map: dict[str, tuple[int, float]] = {
            cid: (idx, bm25_abs) for idx, (cid, bm25_abs) in enumerate(fts_hits, start=1)
        }
        vec_rank_map: dict[str, tuple[int, float]] = {
            cid: (idx, dist) for idx, (cid, dist) in enumerate(vec_hits, start=1)
        }
        union_ids = list(dict.fromkeys([*vec_rank_map.keys(), *fts_rank_map.keys()]))
        if not union_ids:
            return _LoreSearchOutcome(
                hits=[],
                coverage=coverage,
                used_rerank=False,
                used_vector=used_vector,
                used_fts=used_fts,
                degraded_to_fts=degraded_to_fts,
                embedding_mismatch=embedding_mismatch,
                embedding_model=effective_model,
                embedding_dim=effective_dim,
                warnings=warnings,
            )

        rows_by_id = await ctx.run_read(
            lambda conn: self._load_chunk_rows_sync(conn, union_ids)
        )

        # Normalize display score against theoretical best RRF for active channels.
        active_channels = (1 if vec_hits else 0) + (1 if fts_hits else 0)
        max_possible_rrf = (active_channels / float(RRF_K + 1)) if active_channels > 0 else 1.0

        fused: list[_FusedChunkCandidate] = []
        for cid in union_ids:
            row = rows_by_id.get(cid)
            if row is None:
                continue
            vec_info = vec_rank_map.get(cid)
            fts_info = fts_rank_map.get(cid)

            rrf = 0.0
            vec_rank: int | None = None
            vec_dist: float | None = None
            vec_score: float | None = None
            if vec_info is not None:
                vec_rank, raw_dist = vec_info
                rrf += 1.0 / float(RRF_K + vec_rank)
                vec_dist = round(raw_dist, 6)
                vec_score = round(max(0.0, min(1.0, 1.0 - raw_dist)), 4)

            fts_rank: int | None = None
            fts_score: float | None = None
            if fts_info is not None:
                fts_rank, raw_bm25_abs = fts_info
                rrf += 1.0 / float(RRF_K + fts_rank)
                fts_score = round(raw_bm25_abs, 4)

            raw_display = min(1.0, rrf / max_possible_rrf)
            if fts_rank is None and vec_score is not None:
                # Calibrate vector-only hits by cosine similarity so out-of-domain queries
                # do not falsely display a flat 0.50 RRF score.
                raw_display = min(raw_display, vec_score)
            display_score = round(raw_display, 4)
            fused.append(
                _FusedChunkCandidate(
                    chunk_id=cid,
                    document_id=str(row["document_id"]),
                    document_title=str(row["document_title"]),
                    document_category=row["document_category"],
                    seq_index=int(row["seq_index"]),
                    heading_path=str(row["heading_path"] or ""),
                    content=str(row["content"]),
                    token_estimate=int(row["token_estimate"]),
                    linked_entity_ids=_parse_json_str_list(row["linked_entity_ids_json"]),
                    is_manual_edited=bool(row["is_manual_edited"]),
                    embedding_status=row["embedding_status"],
                    updated_at=str(row["updated_at"] or ""),
                    rrf_score=round(rrf, 6),
                    display_score=display_score,
                    vector_rank=vec_rank,
                    vector_score=vec_score,
                    vector_distance=vec_dist,
                    fts_rank=fts_rank,
                    fts_score=fts_score,
                )
            )

        fused.sort(
            key=lambda item: (
                -item.rrf_score,
                min(item.vector_rank or 10**9, item.fts_rank or 10**9),
                item.seq_index,
                item.chunk_id,
            )
        )

        # 4. Optional Rerank on Top-20 fused candidates with automatic RRF fallback on failure.
        should_rerank = (
            request.useRerank if request.useRerank is not None else rerank_globally_enabled
        )
        used_rerank = False
        final_candidates: list[_FusedChunkCandidate] = fused[: request.topK]

        if should_rerank and fused:
            pool_size = min(len(fused), max(RERANK_CANDIDATE_LIMIT, request.topK))
            rerank_pool = fused[:pool_size]
            rerank_docs = [
                build_chunk_index_text(
                    item.heading_path,
                    item.content,
                    document_title=item.document_title,
                )
                for item in rerank_pool
            ]
            try:
                rerank_res = await self._model_client.rerank_documents(
                    query=request.query,
                    documents=rerank_docs,
                    top_n=min(len(rerank_pool), request.topK),
                    task="lore",
                )
                reranked: list[_FusedChunkCandidate] = []
                for rr_item in rerank_res.results:
                    cand = rerank_pool[rr_item.index]
                    cand.rerank_score = round(rr_item.score, 4)
                    cand.display_score = round(rr_item.score, 4)
                    reranked.append(cand)
                if reranked:
                    final_candidates = reranked[: request.topK]
                    used_rerank = True
            except ModelNotConfiguredError as exc:
                warnings.append(
                    f"已开启 Rerank，但模型未完整配置（{exc.message}），已自动回退至 RRF 融合排序"
                )
            except AppError as exc:
                logger.warning("Rerank failed, falling back to RRF: %s", exc.message)
                warnings.append(
                    f"Rerank 重排调用失败（{exc.message}），已自动回退至 RRF 融合排序"
                )
            except Exception as exc:
                logger.exception("Unexpected error during Rerank, falling back to RRF")
                warnings.append(
                    f"Rerank 重排异常（{exc}），已自动回退至 RRF 融合排序"
                )

        hits = [
            LoreSearchHitResponse(
                chunkId=item.chunk_id,
                documentId=item.document_id,
                documentTitle=item.document_title,
                documentCategory=item.document_category,
                seqIndex=item.seq_index,
                headingPath=item.heading_path,
                content=item.content,
                charCount=len(item.content),
                tokenEstimate=item.token_estimate,
                linkedEntityIds=item.linked_entity_ids,
                referencedAssetIds=extract_gamelore_references(item.content).asset_ids,
                isManualEdited=item.is_manual_edited,
                embeddingStatus=item.embedding_status,
                updatedAt=item.updated_at,
                score=item.display_score,
                rrfScore=item.rrf_score,
                rerankScore=item.rerank_score,
                vectorRank=item.vector_rank,
                vectorScore=item.vector_score,
                vectorDistance=item.vector_distance,
                ftsRank=item.fts_rank,
                ftsScore=item.fts_score,
                matchedTerms=find_matched_terms(
                    request.query,
                    query_terms,
                    build_chunk_index_text(item.heading_path, item.content),
                ),
            )
            for item in final_candidates
        ]

        return _LoreSearchOutcome(
            hits=hits,
            coverage=coverage,
            used_rerank=used_rerank,
            used_vector=used_vector,
            used_fts=used_fts,
            degraded_to_fts=degraded_to_fts,
            embedding_mismatch=embedding_mismatch,
            embedding_model=effective_model,
            embedding_dim=effective_dim,
            warnings=warnings,
        )

    @classmethod
    def _run_fts_recall_sync(
        cls,
        conn: sqlite3.Connection,
        *,
        and_query: str,
        or_query: str | None,
        category: str | None,
        document_id: str | None,
        entity_filter: _EntityFilterSpec | None,
        limit: int,
    ) -> list[tuple[str, float]]:
        extra_clauses: list[str] = []
        extra_params: list[Any] = []
        if category is not None:
            extra_clauses.append("d.category = ?")
            extra_params.append(category)
        if document_id is not None:
            extra_clauses.append("c.document_id = ?")
            extra_params.append(document_id)
        extra_sql = f" AND {' AND '.join(extra_clauses)}" if extra_clauses else ""

        sql = f"""
            SELECT
                f.chunk_id,
                bm25(chunks_fts) AS bm25_rank,
                c.heading_path,
                c.content,
                c.linked_entity_ids_json
            FROM chunks_fts f
            INNER JOIN chunks c ON c.id = f.chunk_id
            INNER JOIN documents d ON d.id = c.document_id
            WHERE chunks_fts MATCH ?{extra_sql}
            ORDER BY bm25_rank ASC, c.seq_index ASC
            LIMIT ?
        """

        fetch_limit = min(MAX_KNN_CANDIDATES, limit * 8) if entity_filter is not None else limit
        results: list[tuple[str, float]] = []
        seen: set[str] = set()

        def _consume(rows: list[sqlite3.Row]) -> None:
            for row in rows:
                cid = str(row["chunk_id"])
                if cid in seen:
                    continue
                if entity_filter is not None and not cls._chunk_matches_entity_filter(
                    linked_entity_ids=_parse_json_str_list(row["linked_entity_ids_json"]),
                    heading_path=str(row["heading_path"] or ""),
                    content=str(row["content"] or ""),
                    entity_filter=entity_filter,
                ):
                    continue
                seen.add(cid)
                results.append((cid, abs(float(row["bm25_rank"]))))
                if len(results) >= limit:
                    break

        try:
            and_rows = conn.execute(sql, [and_query, *extra_params, fetch_limit]).fetchall()
        except sqlite3.OperationalError as exc:
            logger.warning("FTS5 AND query failed (%s): %s", and_query, exc)
            and_rows = []
        _consume(and_rows)

        if len(results) < limit and or_query is not None and or_query != and_query:
            try:
                or_rows = conn.execute(sql, [or_query, *extra_params, fetch_limit]).fetchall()
            except sqlite3.OperationalError as exc:
                logger.warning("FTS5 OR query failed (%s): %s", or_query, exc)
                or_rows = []
            _consume(or_rows)

        return results

    @classmethod
    def _run_vec_recall_sync(
        cls,
        conn: sqlite3.Connection,
        *,
        query_blob: bytes,
        query_vec: list[float],
        knn_limit: int,
        category: str | None,
        document_id: str | None,
        entity_filter: _EntityFilterSpec | None,
        result_limit: int,
    ) -> list[tuple[str, float]]:
        if category is None and document_id is None and entity_filter is None:
            vec_rows = conn.execute(
                """
                SELECT chunk_id, distance
                FROM chunks_vec
                WHERE embedding MATCH ? AND k = ?
                ORDER BY distance ASC
                """,
                (query_blob, knn_limit),
            ).fetchall()
            return [(str(r["chunk_id"]), float(r["distance"])) for r in vec_rows][:result_limit]

        # Pre-filter matching chunk IDs in SQLite and rank via exact cosine similarity so
        # games with >4096 chunks never suffer silent KNN filter truncation.
        clauses: list[str] = []
        params: list[Any] = []
        if category is not None:
            clauses.append("d.category = ?")
            params.append(category)
        if document_id is not None:
            clauses.append("c.document_id = ?")
            params.append(document_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        if entity_filter is None:
            rows = conn.execute(
                f"""
                SELECT c.id
                FROM chunks c
                INNER JOIN documents d ON d.id = c.document_id
                {where_sql}
                """,
                params,
            ).fetchall()
            allowed_ids = [str(r["id"]) for r in rows]
        else:
            rows = conn.execute(
                f"""
                SELECT c.id, c.heading_path, c.content, c.linked_entity_ids_json
                FROM chunks c
                INNER JOIN documents d ON d.id = c.document_id
                {where_sql}
                """,
                params,
            ).fetchall()
            allowed_ids = [
                str(r["id"])
                for r in rows
                if cls._chunk_matches_entity_filter(
                    linked_entity_ids=_parse_json_str_list(r["linked_entity_ids_json"]),
                    heading_path=str(r["heading_path"] or ""),
                    content=str(r["content"] or ""),
                    entity_filter=entity_filter,
                )
            ]

        if not allowed_ids:
            return []

        return rank_filtered_vectors_exact_sync(
            conn,
            table_name="chunks_vec",
            id_column="chunk_id",
            allowed_ids=allowed_ids,
            query_vec=query_vec,
            limit=result_limit,
        )

    @staticmethod
    def _load_chunk_rows_sync(
        conn: sqlite3.Connection,
        chunk_ids: list[str],
    ) -> dict[str, sqlite3.Row]:
        if not chunk_ids:
            return {}
        placeholders = ", ".join("?" for _ in chunk_ids)
        rows = conn.execute(
            f"""
            SELECT
                c.id, c.document_id, c.seq_index, c.heading_path, c.content,
                c.token_estimate, c.linked_entity_ids_json, c.is_manual_edited,
                c.embedding_status, c.updated_at,
                d.title AS document_title, d.category AS document_category
            FROM chunks c
            INNER JOIN documents d ON d.id = c.document_id
            WHERE c.id IN ({placeholders})
            """,
            chunk_ids,
        ).fetchall()
        return {str(r["id"]): r for r in rows}

    # ------------------------------------------------------------------
    # Entity + Relation Web Retrieval & Cross-channel Linkage
    # ------------------------------------------------------------------

    def _search_entities_sync(
        self,
        conn: sqlite3.Connection,
        *,
        game_id: str,
        query: str,
        query_terms: list[str],
        top_k: int,
        entity_type: EntityType | None,
        focus_entity_id: str | None,
        lore_hits: list[LoreSearchHitResponse],
        asset_hits: list[AssetSearchHitResponse],
        lore_used_rerank: bool = False,
        assets_used_rerank: bool = False,
    ) -> list[EntitySearchHitResponse]:
        entity_rows = conn.execute(
            """
            SELECT
                e.id, e.type, e.name, e.folder_path, e.aliases_json, e.faction, e.summary,
                e.personality_speech, e.visual_anchor, e.extra_json,
                e.cover_asset_id, e.created_at, e.updated_at,
                ca.id AS verified_cover_id
            FROM entities e
            LEFT JOIN assets ca ON ca.id = e.cover_asset_id
            ORDER BY e.updated_at DESC, e.name COLLATE NOCASE ASC
            """
        ).fetchall()
        if not entity_rows:
            return []

        rows_by_id: dict[str, sqlite3.Row] = {str(r["id"]): r for r in entity_rows}
        aliases_by_id: dict[str, list[str]] = {
            eid: _parse_json_str_list(row["aliases_json"]) for eid, row in rows_by_id.items()
        }
        extra_by_id: dict[str, dict[str, Any]] = {
            eid: _parse_json_dict(row["extra_json"]) for eid, row in rows_by_id.items()
        }

        relation_rows = conn.execute(
            """
            SELECT
                id, source_entity_id, target_entity_id,
                relation_type, description, stage, created_at
            FROM entity_relations
            ORDER BY created_at DESC, id ASC
            """
        ).fetchall()

        # Index relations per entity for O(1) lookup and 1-hop propagation.
        relations_by_entity: dict[str, list[sqlite3.Row]] = {eid: [] for eid in rows_by_id}
        for rrow in relation_rows:
            src_id = str(rrow["source_entity_id"])
            dst_id = str(rrow["target_entity_id"])
            if src_id in relations_by_entity and dst_id in relations_by_entity:
                relations_by_entity[src_id].append(rrow)
                relations_by_entity[dst_id].append(rrow)

        # Scope to focus entity + its 1-hop neighbors when entityId filter is active.
        allowed_ids: set[str] | None = None
        if focus_entity_id is not None:
            if focus_entity_id not in rows_by_id:
                return []
            allowed_ids = {focus_entity_id}
            for rrow in relations_by_entity.get(focus_entity_id, []):
                allowed_ids.add(str(rrow["source_entity_id"]))
                allowed_ids.add(str(rrow["target_entity_id"]))

        q_lower = query.strip().casefold()
        scores: dict[str, _EntityScoreAcc] = {}

        def _acc(eid: str) -> _EntityScoreAcc:
            acc = scores.get(eid)
            if acc is None:
                acc = _EntityScoreAcc()
                scores[eid] = acc
            return acc

        # Stage A: Direct multi-field scoring across entity attributes.
        for eid, row in rows_by_id.items():
            if allowed_ids is not None and eid not in allowed_ids:
                continue

            name = str(row["name"])
            aliases = aliases_by_id[eid]
            faction = str(row["faction"])
            summary = str(row["summary"])
            personality = str(row["personality_speech"])
            visual_anchor = str(row["visual_anchor"])
            extra_text = _flatten_extra_text(extra_by_id[eid])

            field_scores: list[tuple[EntityMatchSource, float]] = []

            name_score = _score_identifier_text(
                name,
                q_lower=q_lower,
                terms=query_terms,
                exact_weight=12.0,
                reverse_weight=10.0,
                forward_weight=9.0,
                term_weight=4.5,
            )
            if name_score > 0.0:
                field_scores.append(("name", name_score))

            best_alias_score = 0.0
            for alias in aliases:
                s = _score_identifier_text(
                    alias,
                    q_lower=q_lower,
                    terms=query_terms,
                    exact_weight=11.0,
                    reverse_weight=9.2,
                    forward_weight=8.5,
                    term_weight=4.0,
                )
                if s > best_alias_score:
                    best_alias_score = s
            if best_alias_score > 0.0:
                field_scores.append(("alias", best_alias_score))

            faction_score = _score_identifier_text(
                faction,
                q_lower=q_lower,
                terms=query_terms,
                exact_weight=6.5,
                reverse_weight=6.0,
                forward_weight=5.5,
                term_weight=3.2,
            )
            if faction_score > 0.0:
                field_scores.append(("faction", faction_score))

            visual_score = _score_long_text(
                visual_anchor,
                q_lower=q_lower,
                terms=query_terms,
                phrase_weight=6.2,
                term_weight=4.8,
            )
            if visual_score > 0.0:
                field_scores.append(("visual_anchor", visual_score))

            summary_score = _score_long_text(
                summary,
                q_lower=q_lower,
                terms=query_terms,
                phrase_weight=5.0,
                term_weight=3.8,
            )
            if summary_score > 0.0:
                field_scores.append(("summary", summary_score))

            personality_score = _score_long_text(
                personality,
                q_lower=q_lower,
                terms=query_terms,
                phrase_weight=4.5,
                term_weight=3.4,
            )
            if personality_score > 0.0:
                field_scores.append(("personality_speech", personality_score))

            extra_score = _score_long_text(
                extra_text,
                q_lower=q_lower,
                terms=query_terms,
                phrase_weight=3.6,
                term_weight=2.6,
            )
            if extra_score > 0.0:
                field_scores.append(("extra", extra_score))

            if field_scores:
                acc = _acc(eid)
                ident_total = 0.0
                desc_scores: list[float] = []
                for src, val in field_scores:
                    acc.sources.add(src)
                    if src in ("name", "alias"):
                        ident_total += val
                    elif src == "faction":
                        # Faction alone should not overpower an explicitly named entity.
                        desc_scores.append(val)
                    else:
                        desc_scores.append(val)
                # Combine descriptive/secondary fields with diminishing returns so repeated
                # mentions across summary/visual_anchor/extra cannot outrank explicit name hits.
                desc_total = 0.0
                if desc_scores:
                    desc_scores.sort(reverse=True)
                    desc_total = desc_scores[0] + 0.35 * sum(desc_scores[1:])
                combined_direct = ident_total + desc_total
                acc.raw_score += combined_direct
                acc.direct_score += combined_direct

        # Stage B: Relation text matching + 1-hop relation web propagation.
        matched_relation_ids: set[str] = set()
        direct_anchors = {
            eid: acc.direct_score
            for eid, acc in scores.items()
            if acc.direct_score >= 4.0
        }

        for rrow in relation_rows:
            rel_id = str(rrow["id"])
            src_id = str(rrow["source_entity_id"])
            dst_id = str(rrow["target_entity_id"])
            if src_id not in rows_by_id or dst_id not in rows_by_id:
                continue

            rel_text = " ".join(
                part
                for part in (
                    str(rrow["relation_type"] or "").strip(),
                    str(rrow["description"] or "").strip(),
                    str(rrow["stage"] or "").strip(),
                )
                if part
            )
            rel_text_score = _score_long_text(
                rel_text,
                q_lower=q_lower,
                terms=query_terms,
                phrase_weight=4.8,
                term_weight=3.8,
            )
            if rel_text_score > 0.0:
                matched_relation_ids.add(rel_id)
                for endpoint_id in (src_id, dst_id):
                    if allowed_ids is not None and endpoint_id not in allowed_ids:
                        continue
                    acc = _acc(endpoint_id)
                    acc.raw_score += rel_text_score
                    acc.sources.add("relation")

            # Propagate from strongly matched anchor entity to its 1-hop neighbor.
            src_anchor = direct_anchors.get(src_id, 0.0)
            dst_anchor = direct_anchors.get(dst_id, 0.0)
            if src_anchor > 0.0 and (allowed_ids is None or dst_id in allowed_ids):
                neighbor_acc = _acc(dst_id)
                boost = 3.2 if rel_text_score > 0.0 else 2.0
                neighbor_acc.raw_score += boost
                neighbor_acc.sources.add("relation")
            if dst_anchor > 0.0 and (allowed_ids is None or src_id in allowed_ids):
                neighbor_acc = _acc(src_id)
                boost = 3.2 if rel_text_score > 0.0 else 2.0
                neighbor_acc.raw_score += boost
                neighbor_acc.sources.add("relation")

        # Stage C: Cross-channel linkage in mode="all" (lore hits & visual asset hits).
        # Skip irrelevant low-scoring hits so negative/out-of-domain queries never pollute entities.
        qualifying_lore_hits = [
            lhit
            for lhit in lore_hits
            if (
                (lore_used_rerank and lhit.score >= ENTITY_RERANK_PROPAGATION_MIN_SCORE)
                or (
                    not lore_used_rerank
                    and (
                        lhit.ftsRank is not None
                        or lhit.score >= ENTITY_VECTOR_PROPAGATION_MIN_SCORE
                    )
                )
            )
        ]
        if qualifying_lore_hits:
            # Explicit linkedEntityIds from matched lore chunks.
            for rank_idx, lhit in enumerate(qualifying_lore_hits):
                rank_decay = 1.0 / (1.0 + rank_idx * 0.2)
                for linked_eid in lhit.linkedEntityIds:
                    if linked_eid not in rows_by_id:
                        continue
                    if allowed_ids is not None and linked_eid not in allowed_ids:
                        continue
                    acc = _acc(linked_eid)
                    acc.raw_score += 3.0 * lhit.score * rank_decay
                    acc.sources.add("lore_link")

            # Implicit name/alias mentions inside top lore chunks so unlinked docs still link.
            top_lore_texts = [
                (
                    lhit.score / (1.0 + idx * 0.25),
                    build_chunk_index_text(
                        lhit.headingPath,
                        lhit.content,
                        document_title=lhit.documentTitle,
                    ).casefold(),
                )
                for idx, lhit in enumerate(qualifying_lore_hits[:5])
            ]
            for eid, row in rows_by_id.items():
                if allowed_ids is not None and eid not in allowed_ids:
                    continue
                mention_tokens = [
                    tok.casefold()
                    for tok in [str(row["name"]).strip(), *aliases_by_id[eid]]
                    if len(tok.strip()) >= 2
                ]
                if not mention_tokens:
                    continue
                best_mention_boost = 0.0
                for weight, chunk_text in top_lore_texts:
                    if any(tok in chunk_text for tok in mention_tokens):
                        best_mention_boost = max(best_mention_boost, 2.0 * weight)
                if best_mention_boost > 0.0:
                    acc = _acc(eid)
                    acc.raw_score += best_mention_boost
                    acc.sources.add("lore_link")

        qualifying_asset_hits = [
            ahit
            for ahit in asset_hits
            if (
                (assets_used_rerank and ahit.score >= ENTITY_RERANK_PROPAGATION_MIN_SCORE)
                or (
                    not assets_used_rerank
                    and ahit.score >= ENTITY_VECTOR_PROPAGATION_MIN_SCORE
                )
            )
        ]
        if qualifying_asset_hits:
            for rank_idx, ahit in enumerate(qualifying_asset_hits):
                rank_decay = 1.0 / (1.0 + rank_idx * 0.2)
                seen_in_asset: set[str] = set()
                for binding in ahit.asset.entities:
                    eid = binding.entityId
                    if eid in seen_in_asset or eid not in rows_by_id:
                        continue
                    if allowed_ids is not None and eid not in allowed_ids:
                        continue
                    seen_in_asset.add(eid)
                    acc = _acc(eid)
                    acc.raw_score += 2.6 * ahit.score * rank_decay
                    acc.sources.add("asset_link")

        # Stage D: Guarantee focused entity appears when entityId filter is active.
        if focus_entity_id is not None and focus_entity_id in rows_by_id:
            acc = _acc(focus_entity_id)
            if acc.raw_score < 0.8:
                acc.raw_score = max(acc.raw_score, 0.8)
            acc.sources.add("filter_focus")

        # Apply optional entityType filter and sort by relevance.
        ranked_entries: list[tuple[str, _EntityScoreAcc]] = []
        for eid, acc in scores.items():
            if acc.raw_score <= 0.0:
                continue
            row = rows_by_id[eid]
            if entity_type is not None and row["type"] != entity_type:
                continue
            ranked_entries.append((eid, acc))

        if not ranked_entries:
            return []

        ranked_entries.sort(
            key=lambda pair: (
                -round(pair[1].raw_score, 4),
                -round(pair[1].direct_score, 4),
                0 if pair[0] == focus_entity_id else 1,
                str(rows_by_id[pair[0]]["name"]).casefold(),
            )
        )
        top_entries = ranked_entries[:top_k]
        top_ids = [eid for eid, _ in top_entries]
        top_id_set = set(top_ids)

        # Hydrate asset counts, fallback covers, bound asset previews, and relation summaries.
        asset_counts, fallback_covers, bound_assets_map = self._load_entity_assets_for_hits_sync(
            conn,
            game_id=game_id,
            entity_ids=top_ids,
        )

        # Collect entity IDs referenced in top entities' relations to fetch summaries in one query.
        summary_needed_ids: set[str] = set(top_ids)
        for eid in top_ids:
            for rrow in relations_by_entity.get(eid, []):
                summary_needed_ids.add(str(rrow["source_entity_id"]))
                summary_needed_ids.add(str(rrow["target_entity_id"]))

        summaries_map = self._load_entity_summaries_sync(
            conn,
            game_id=game_id,
            entity_ids=list(summary_needed_ids),
            rows_by_id=rows_by_id,
        )

        hits: list[EntitySearchHitResponse] = []
        for eid, acc in top_entries:
            row = rows_by_id[eid]
            aliases = aliases_by_id[eid]
            extra = extra_by_id[eid]
            effective_cover = row["verified_cover_id"] or fallback_covers.get(eid)
            all_entity_rels = relations_by_entity.get(eid, [])

            # Sort relations: query-matched edges first, then edges to other matched entities.
            def _rel_sort_key(
                rel_row: sqlite3.Row,
                cur_eid: str = eid,
            ) -> tuple[int, int, str]:
                other_id = (
                    str(rel_row["target_entity_id"])
                    if str(rel_row["source_entity_id"]) == cur_eid
                    else str(rel_row["source_entity_id"])
                )
                return (
                    0 if str(rel_row["id"]) in matched_relation_ids else 1,
                    0 if other_id in top_id_set else 1,
                    str(rel_row["created_at"]),
                )

            sorted_rels = sorted(all_entity_rels, key=_rel_sort_key)

            rel_items: list[EntityRelationDetailItem] = []
            rel_text_parts: list[str] = []
            for rrow in sorted_rels[:MAX_ENTITY_RELATIONS_PREVIEW]:
                src_id = str(rrow["source_entity_id"])
                dst_id = str(rrow["target_entity_id"])
                src_summary = summaries_map.get(src_id)
                dst_summary = summaries_map.get(dst_id)
                if src_summary is None or dst_summary is None:
                    continue
                is_outgoing = src_id == eid
                other_summary = dst_summary if is_outgoing else src_summary
                rel_type = str(rrow["relation_type"])
                rel_desc = str(rrow["description"])
                rel_stage = str(rrow["stage"])
                rel_text_parts.extend([rel_type, rel_desc, rel_stage, other_summary.name])
                rel_items.append(
                    EntityRelationDetailItem(
                        id=str(rrow["id"]),
                        sourceEntityId=src_id,
                        targetEntityId=dst_id,
                        relationType=rel_type,
                        description=rel_desc,
                        stage=rel_stage,
                        createdAt=str(rrow["created_at"]),
                        sourceEntity=src_summary,
                        targetEntity=dst_summary,
                        direction="outgoing" if is_outgoing else "incoming",
                        otherEntity=other_summary,
                    )
                )

            entity_item = EntityListItemResponse(
                id=eid,
                type=row["type"],
                name=str(row["name"]),
                folderPath=str(row["folder_path"] or ""),
                aliases=aliases,
                faction=str(row["faction"]),
                summary=str(row["summary"]),
                personalitySpeech=str(row["personality_speech"]),
                visualAnchor=str(row["visual_anchor"]),
                extra=extra,
                coverAssetId=row["cover_asset_id"],
                effectiveCoverAssetId=effective_cover,
                coverThumbUrl=_build_asset_thumb_url(game_id, effective_cover),
                assetCount=asset_counts.get(eid, 0),
                relationCount=len(all_entity_rels),
                refUri=build_ref_uri("entity", eid),
                createdAt=str(row["created_at"]),
                updatedAt=str(row["updated_at"]),
            )

            combined_text = " ".join(
                [
                    entity_item.name,
                    *aliases,
                    entity_item.faction,
                    entity_item.summary,
                    entity_item.personalitySpeech,
                    entity_item.visualAnchor,
                    _flatten_extra_text(extra),
                    *rel_text_parts,
                ]
            )
            matched_terms = find_matched_terms(query, query_terms, combined_text)
            # Also include reverse-contained entity name/aliases so UI highlights them clearly.
            for candidate_tok in [entity_item.name, *aliases, entity_item.faction]:
                cleaned_tok = candidate_tok.strip()
                if (
                    len(cleaned_tok) >= 2
                    and cleaned_tok.casefold() in q_lower
                    and all(t.casefold() != cleaned_tok.casefold() for t in matched_terms)
                ):
                    matched_terms.insert(0, cleaned_tok)

            ordered_sources = sorted(
                acc.sources,
                key=lambda s: _ENTITY_SOURCE_PRIORITY.get(s, 99),
            )
            # Smooth monotonic normalization avoids clamping multiple top entities at 1.0.
            normalized_score = round(acc.raw_score / (acc.raw_score + 10.0), 4)

            hits.append(
                EntitySearchHitResponse(
                    entity=entity_item,
                    score=normalized_score,
                    matchSources=ordered_sources,
                    matchedTerms=matched_terms[:16],
                    relations=rel_items,
                    assets=bound_assets_map.get(eid, []),
                )
            )

        return hits

    @staticmethod
    def _load_entity_assets_for_hits_sync(
        conn: sqlite3.Connection,
        *,
        game_id: str,
        entity_ids: list[str],
    ) -> tuple[dict[str, int], dict[str, str], dict[str, list[EntityBoundAssetItem]]]:
        if not entity_ids:
            return {}, {}, {}
        placeholders = ", ".join("?" for _ in entity_ids)
        rows = conn.execute(
            f"""
            SELECT
                ae.entity_id, ae.asset_id, ae.asset_role, ae.note, ae.sort_order,
                ae.created_at AS bind_created_at,
                a.original_name, a.mime_type, a.width, a.height,
                a.tags_json, a.vlm_caption, a.vlm_caption_source, a.vlm_status
            FROM asset_entities ae
            INNER JOIN assets a ON a.id = ae.asset_id
            WHERE ae.entity_id IN ({placeholders})
            ORDER BY
                ae.entity_id ASC,
                CASE WHEN ae.asset_role = 'default_portrait' THEN 0 ELSE 1 END ASC,
                ae.sort_order ASC,
                ae.created_at ASC
            """,
            entity_ids,
        ).fetchall()

        distinct_assets: dict[str, set[str]] = {eid: set() for eid in entity_ids}
        fallback_covers: dict[str, str] = {}
        previews: dict[str, list[EntityBoundAssetItem]] = {eid: [] for eid in entity_ids}

        for row in rows:
            eid = str(row["entity_id"])
            aid = str(row["asset_id"])
            distinct_assets.setdefault(eid, set()).add(aid)
            if eid not in fallback_covers:
                fallback_covers[eid] = aid
            items = previews.setdefault(eid, [])
            if len(items) < MAX_ENTITY_ASSETS_PREVIEW:
                items.append(
                    EntityBoundAssetItem(
                        assetId=aid,
                        originalName=str(row["original_name"]),
                        mimeType=str(row["mime_type"]),
                        width=int(row["width"]),
                        height=int(row["height"]),
                        assetRole=row["asset_role"],
                        note=str(row["note"]),
                        sortOrder=int(row["sort_order"]),
                        tags=_parse_json_str_list(row["tags_json"]),
                        vlmCaption=str(row["vlm_caption"]),
                        vlmCaptionSource=row["vlm_caption_source"],
                        vlmStatus=row["vlm_status"],
                        thumbUrl=_build_asset_thumb_url(game_id, aid) or "",
                        fileUrl=_build_asset_file_url(game_id, aid),
                        createdAt=str(row["bind_created_at"]),
                    )
                )

        counts = {eid: len(aid_set) for eid, aid_set in distinct_assets.items()}
        return counts, fallback_covers, previews

    @staticmethod
    def _load_entity_summaries_sync(
        conn: sqlite3.Connection,
        *,
        game_id: str,
        entity_ids: list[str],
        rows_by_id: dict[str, sqlite3.Row],
    ) -> dict[str, EntitySummaryResponse]:
        unique_ids = [eid for eid in dict.fromkeys(entity_ids) if eid in rows_by_id]
        if not unique_ids:
            return {}

        placeholders = ", ".join("?" for _ in unique_ids)
        cover_rows = conn.execute(
            f"""
            SELECT ae.entity_id, ae.asset_id
            FROM asset_entities ae
            INNER JOIN assets a ON a.id = ae.asset_id
            WHERE ae.entity_id IN ({placeholders})
            ORDER BY
                ae.entity_id ASC,
                CASE WHEN ae.asset_role = 'default_portrait' THEN 0 ELSE 1 END ASC,
                ae.sort_order ASC,
                ae.created_at ASC
            """,
            unique_ids,
        ).fetchall()
        fallback_covers: dict[str, str] = {}
        for crow in cover_rows:
            eid = str(crow["entity_id"])
            if eid not in fallback_covers:
                fallback_covers[eid] = str(crow["asset_id"])

        summaries: dict[str, EntitySummaryResponse] = {}
        for eid in unique_ids:
            row = rows_by_id[eid]
            effective_cover = row["verified_cover_id"] or fallback_covers.get(eid)
            summaries[eid] = EntitySummaryResponse(
                id=eid,
                type=row["type"],
                name=str(row["name"]),
                faction=str(row["faction"]),
                coverAssetId=row["cover_asset_id"],
                coverThumbUrl=_build_asset_thumb_url(game_id, effective_cover),
            )
        return summaries

    # ------------------------------------------------------------------
    # Non-silent Lexical Fallback for Visual Assets in mode="all"
    # ------------------------------------------------------------------

    def _search_assets_lexical_sync(
        self,
        conn: sqlite3.Connection,
        *,
        game_id: str,
        game_record: GameRecord,
        query: str,
        query_terms: list[str],
        top_k: int,
        entity_id: str | None,
        asset_role: str | None,
        tags: list[str],
        vlm_status: str | None,
    ) -> list[AssetSearchHitResponse]:
        asset_rows = conn.execute(
            """
            SELECT
                id, original_name, storage_name, thumb_name, mime_type,
                file_size, width, height, sha256, tags_json,
                vlm_caption, vlm_caption_source, vlm_status, vlm_error,
                created_at, updated_at
            FROM assets
            ORDER BY created_at DESC, id ASC
            """
        ).fetchall()
        if not asset_rows:
            return []

        asset_ids = [str(r["id"]) for r in asset_rows]
        bindings_map = AssetVectorService._load_bindings_map_sync(
            conn,
            game_id=game_id,
            asset_ids=asset_ids,
        )
        cover_map = AssetVectorService._load_cover_map_sync(conn, asset_ids)

        # Load entity aliases for better reverse containment on bound entities.
        alias_rows = conn.execute("SELECT id, aliases_json FROM entities").fetchall()
        entity_aliases = {
            str(r["id"]): _parse_json_str_list(r["aliases_json"]) for r in alias_rows
        }

        q_lower = query.strip().casefold()
        required_tags_lower = {t.casefold() for t in tags}

        scored: list[tuple[float, AssetSearchHitResponse]] = []
        for row in asset_rows:
            aid = str(row["id"])
            if vlm_status is not None and row["vlm_status"] != vlm_status:
                continue

            row_tags = _parse_json_str_list(row["tags_json"])
            if required_tags_lower:
                tag_keys = {t.casefold() for t in row_tags}
                if not required_tags_lower.issubset(tag_keys):
                    continue

            row_bindings = bindings_map.get(aid, [])
            if not AssetVectorService._matches_entity_role_filters(
                row_bindings,
                entity_id=entity_id,
                asset_role=asset_role,
            ):
                continue

            caption = str(row["vlm_caption"] or "")
            original_name = str(row["original_name"] or "")

            raw_score = 0.0
            raw_score += _score_long_text(
                caption,
                q_lower=q_lower,
                terms=query_terms,
                phrase_weight=6.5,
                term_weight=5.0,
            )

            best_tag_score = 0.0
            for tag in row_tags:
                ts = _score_identifier_text(
                    tag,
                    q_lower=q_lower,
                    terms=query_terms,
                    exact_weight=6.0,
                    reverse_weight=5.5,
                    forward_weight=5.0,
                    term_weight=3.2,
                )
                if ts > best_tag_score:
                    best_tag_score = ts
            raw_score += best_tag_score

            best_binding_score = 0.0
            binding_text_parts: list[str] = []
            for binding in row_bindings:
                role_label = ASSET_ROLE_ZH_LABELS.get(binding.assetRole, binding.assetRole)
                b_aliases = entity_aliases.get(binding.entityId, [])
                binding_text_parts.extend(
                    [binding.entity.name, *b_aliases, role_label, binding.note]
                )
                for ident in [binding.entity.name, *b_aliases]:
                    bs = _score_identifier_text(
                        ident,
                        q_lower=q_lower,
                        terms=query_terms,
                        exact_weight=7.0,
                        reverse_weight=6.4,
                        forward_weight=5.8,
                        term_weight=3.6,
                    )
                    if bs > best_binding_score:
                        best_binding_score = bs
                role_note_score = _score_long_text(
                    f"{role_label} {binding.note}",
                    q_lower=q_lower,
                    terms=query_terms,
                    phrase_weight=4.0,
                    term_weight=3.0,
                )
                best_binding_score = max(best_binding_score, role_note_score)
            raw_score += best_binding_score

            raw_score += _score_long_text(
                original_name,
                q_lower=q_lower,
                terms=query_terms,
                phrase_weight=3.2,
                term_weight=2.4,
            )

            if raw_score <= 0.0:
                continue

            norm_score = round(min(1.0, raw_score / 10.0), 4)
            combined_text = " ".join([caption, *row_tags, *binding_text_parts, original_name])
            matched_terms = find_matched_terms(query, query_terms, combined_text)
            item = AssetItemResponse(
                id=aid,
                originalName=original_name,
                storageName=str(row["storage_name"]),
                thumbName=str(row["thumb_name"]),
                mimeType=str(row["mime_type"]),
                fileSize=int(row["file_size"]),
                width=int(row["width"]),
                height=int(row["height"]),
                sha256=str(row["sha256"]),
                tags=row_tags,
                vlmCaption=caption,
                vlmCaptionSource=row["vlm_caption_source"],
                vlmStatus=row["vlm_status"],
                vlmError=row["vlm_error"],
                thumbUrl=f"/api/v1/games/{game_id}/assets/{aid}/thumb",
                fileUrl=f"/api/v1/games/{game_id}/assets/{aid}/file",
                refUri=build_ref_uri("asset", aid),
                isGameCover=(game_record.cover_asset_id == aid),
                coverEntityIds=cover_map.get(aid, []),
                entities=row_bindings,
                createdAt=str(row["created_at"]),
                updatedAt=str(row["updated_at"]),
            )
            scored.append(
                (
                    raw_score,
                    AssetSearchHitResponse(
                        asset=item,
                        score=norm_score,
                        distance=round(max(0.0, 1.0 - norm_score), 6),
                        matchMode="lexical",
                        matchedTerms=matched_terms,
                    ),
                )
            )

        scored.sort(
            key=lambda pair: (
                -round(pair[0], 4),
                pair[1].asset.createdAt,
                pair[1].asset.id,
            )
        )
        return [hit for _, hit in scored[:top_k]]
