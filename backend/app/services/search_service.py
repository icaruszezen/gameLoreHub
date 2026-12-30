"""Unified per-game search service combining Chinese FTS5 + sqlite-vec RRF hybrid RAG & Rerank."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from typing import Any

import sqlite_vec

from app.db.game_context import GameContext, GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.errors import AppError, ConflictError, NotFoundError
from app.schemas.search import (
    AssetSearchHitResponse,
    LoreSearchHitResponse,
    SearchMetaResponse,
    SearchRequest,
    SearchResponse,
)
from app.services.asset_vector_service import (
    MAX_KNN_CANDIDATES,
    AssetVectorService,
    read_asset_vector_coverage_sync,
)
from app.services.lore_vector_service import (
    ChunkVectorCoverage,
    read_chunk_vector_coverage_sync,
)
from app.services.model_client import ModelClientService, ModelNotConfiguredError
from app.services.settings_service import SettingsService
from app.services.text_segmentation import (
    build_chunk_index_text,
    build_fts_match_queries,
    find_matched_terms,
)

logger = logging.getLogger("gamelorehub.search_service")

RRF_K = 60
RERANK_CANDIDATE_LIMIT = 20
MAX_LORE_CANDIDATES = 120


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


class SearchService:
    """Orchestrates physically isolated per-game search across lore, assets, and (P3) entities."""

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

    async def search(self, game_id: str, request: SearchRequest) -> SearchResponse:
        """Execute unified per-game search strictly isolated to one game's knowledge.db."""
        if request.mode == "assets":
            return await self._asset_vector_service.search(game_id, request)

        safe_game_id, _record, ctx = await self._resolve_game_context(game_id)
        raw_models = await self._settings_service.get_raw_models_config()
        global_dim = raw_models.embedding.dimensions

        if request.mode == "entities":
            def _read_diag(
                conn: sqlite3.Connection,
            ) -> tuple[ChunkVectorCoverage, int, int]:
                chunk_cov = read_chunk_vector_coverage_sync(conn, global_dim=global_dim)
                asset_cov = read_asset_vector_coverage_sync(conn, global_dim=global_dim)
                total_assets = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
                return chunk_cov, asset_cov.indexed_asset_count, total_assets

            chunk_cov, indexed_assets, total_assets = await ctx.run_read(_read_diag)
            return SearchResponse(
                query=request.query,
                mode=request.mode,
                lore=[],
                entities=[],
                assets=[],
                meta=SearchMetaResponse(
                    usedRerank=False,
                    embeddingMismatch=(chunk_cov.index_status == "dim_mismatch"),
                    indexStatus=chunk_cov.index_status,
                    embeddingModel=chunk_cov.embedding_model,
                    embeddingDim=chunk_cov.embedding_dim,
                    globalEmbeddingDim=global_dim,
                    indexedAssetCount=indexed_assets,
                    totalAssetCount=total_assets,
                    indexedChunkCount=chunk_cov.indexed_chunk_count,
                    totalChunkCount=chunk_cov.total_chunk_count,
                    warning="实体卡片与关系网检索将在 P3（综合检索测试台）阶段接入",
                ),
            )

        # Run hybrid Lore RAG (mode == "lore" or mode == "all").
        lore_outcome = await self._search_lore(
            ctx=ctx,
            request=request,
            global_dim=global_dim,
            rerank_globally_enabled=raw_models.rerank.enabled,
            embedding_configured=bool(
                raw_models.embedding.base_url.strip() and raw_models.embedding.model.strip()
            ),
        )

        # Gather asset counts (and run semantic asset search if mode == "all").
        asset_hits: list[AssetSearchHitResponse] = []
        warnings = list(lore_outcome.warnings)
        embedding_mismatch = lore_outcome.embedding_mismatch

        def _read_asset_counts(conn: sqlite3.Connection) -> tuple[int, int]:
            cov = read_asset_vector_coverage_sync(conn, global_dim=global_dim)
            total_assets = int(conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
            return cov.indexed_asset_count, total_assets

        indexed_assets, total_assets = await ctx.run_read(_read_asset_counts)

        if request.mode == "all":
            assets_req = request.model_copy(update={"mode": "assets"})
            try:
                assets_res = await self._asset_vector_service.search(safe_game_id, assets_req)
                asset_hits = assets_res.assets
                indexed_assets = assets_res.meta.indexedAssetCount
                total_assets = assets_res.meta.totalAssetCount
                if assets_res.meta.embeddingMismatch:
                    embedding_mismatch = True
            except ConflictError as exc:
                if exc.code == "EMBEDDING_DIM_MISMATCH":
                    embedding_mismatch = True
                if exc.message not in warnings:
                    warnings.append(f"以文搜图跳过：{exc.message}")
            except ModelNotConfiguredError:
                # Already surfaced via lore degradation warning when Embedding is unconfigured.
                if not any("Embedding" in w for w in warnings):
                    warnings.append("尚未配置 Embedding 向量模型，已跳过以文搜图")
            except AppError as exc:
                warnings.append(f"以文搜图检索失败：{exc.message}")

        combined_warning = "；".join(dict.fromkeys(w for w in warnings if w)) or None
        return SearchResponse(
            query=request.query,
            mode=request.mode,
            lore=lore_outcome.hits,
            entities=[],
            assets=asset_hits,
            meta=SearchMetaResponse(
                usedRerank=lore_outcome.used_rerank,
                embeddingMismatch=embedding_mismatch,
                indexStatus=lore_outcome.coverage.index_status,
                embeddingModel=lore_outcome.embedding_model,
                embeddingDim=lore_outcome.embedding_dim,
                globalEmbeddingDim=global_dim,
                indexedAssetCount=indexed_assets,
                totalAssetCount=total_assets,
                indexedChunkCount=lore_outcome.coverage.indexed_chunk_count,
                totalChunkCount=lore_outcome.coverage.total_chunk_count,
                usedVector=lore_outcome.used_vector,
                usedFts=lore_outcome.used_fts,
                degradedToFts=lore_outcome.degraded_to_fts,
                warning=combined_warning,
            ),
        )

    async def _search_lore(
        self,
        *,
        ctx: GameContext,
        request: SearchRequest,
        global_dim: int | None,
        rerank_globally_enabled: bool,
        embedding_configured: bool,
    ) -> _LoreSearchOutcome:
        coverage = await ctx.run_read(
            lambda conn: read_chunk_vector_coverage_sync(conn, global_dim=global_dim)
        )
        warnings: list[str] = []
        embedding_mismatch = coverage.index_status == "dim_mismatch"
        used_vector = False
        used_fts = False
        degraded_to_fts = False
        effective_model = coverage.embedding_model
        effective_dim = coverage.embedding_dim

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

        candidate_k = min(MAX_LORE_CANDIDATES, max(RERANK_CANDIDATE_LIMIT, request.topK * 3))
        and_query, or_query, query_terms = build_fts_match_queries(request.query)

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
                    limit=candidate_k,
                )
            )
            used_fts = True

        # 2. sqlite-vec semantic recall with explicit non-silent degradation to FTS5.
        vec_hits: list[tuple[str, float]] = []
        if coverage.index_status == "dim_mismatch":
            embedding_mismatch = True
            degraded_to_fts = True
            warnings.append(
                f"当前游戏向量索引维度（{coverage.embedding_dim}）与全局 Embedding 配置维度"
                f"（{global_dim}）不一致，已降级为中文关键词（FTS5）检索，"
                "请点击「一键重建向量索引」恢复语义召回"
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
                query_vec, emb_meta = await self._model_client.embed_text(request.query)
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
                    has_filters = (
                        request.category is not None or request.documentId is not None
                    )
                    knn_limit = (
                        min(coverage.indexed_chunk_count, MAX_KNN_CANDIDATES)
                        if has_filters
                        else min(coverage.indexed_chunk_count, candidate_k)
                    )
                    vec_hits = await ctx.run_read(
                        lambda conn: self._run_vec_recall_sync(
                            conn,
                            query_blob=query_blob,
                            knn_limit=knn_limit,
                            category=request.category,
                            document_id=request.documentId,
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

            display_score = round(min(1.0, rrf / max_possible_rrf), 4)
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
                build_chunk_index_text(item.heading_path, item.content)
                for item in rerank_pool
            ]
            try:
                rerank_res = await self._model_client.rerank_documents(
                    query=request.query,
                    documents=rerank_docs,
                    top_n=min(len(rerank_pool), request.topK),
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
                isManualEdited=item.is_manual_edited,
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

    @staticmethod
    def _run_fts_recall_sync(
        conn: sqlite3.Connection,
        *,
        and_query: str,
        or_query: str | None,
        category: str | None,
        document_id: str | None,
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
            SELECT f.chunk_id, bm25(chunks_fts) AS bm25_rank
            FROM chunks_fts f
            INNER JOIN chunks c ON c.id = f.chunk_id
            INNER JOIN documents d ON d.id = c.document_id
            WHERE chunks_fts MATCH ?{extra_sql}
            ORDER BY bm25_rank ASC, c.seq_index ASC
            LIMIT ?
        """

        results: list[tuple[str, float]] = []
        seen: set[str] = set()

        try:
            and_rows = conn.execute(sql, [and_query, *extra_params, limit]).fetchall()
        except sqlite3.OperationalError as exc:
            logger.warning("FTS5 AND query failed (%s): %s", and_query, exc)
            and_rows = []

        for row in and_rows:
            cid = str(row["chunk_id"])
            if cid in seen:
                continue
            seen.add(cid)
            results.append((cid, abs(float(row["bm25_rank"]))))

        if len(results) < limit and or_query is not None and or_query != and_query:
            try:
                or_rows = conn.execute(sql, [or_query, *extra_params, limit]).fetchall()
            except sqlite3.OperationalError as exc:
                logger.warning("FTS5 OR query failed (%s): %s", or_query, exc)
                or_rows = []
            for row in or_rows:
                cid = str(row["chunk_id"])
                if cid in seen:
                    continue
                seen.add(cid)
                results.append((cid, abs(float(row["bm25_rank"]))))
                if len(results) >= limit:
                    break

        return results

    @staticmethod
    def _run_vec_recall_sync(
        conn: sqlite3.Connection,
        *,
        query_blob: bytes,
        knn_limit: int,
        category: str | None,
        document_id: str | None,
        result_limit: int,
    ) -> list[tuple[str, float]]:
        vec_rows = conn.execute(
            """
            SELECT chunk_id, distance
            FROM chunks_vec
            WHERE embedding MATCH ? AND k = ?
            ORDER BY distance ASC
            """,
            (query_blob, knn_limit),
        ).fetchall()
        if not vec_rows:
            return []

        ordered = [(str(r["chunk_id"]), float(r["distance"])) for r in vec_rows]
        if category is None and document_id is None:
            return ordered[:result_limit]

        candidate_ids = [cid for cid, _ in ordered]
        placeholders = ", ".join("?" for _ in candidate_ids)
        clauses = [f"c.id IN ({placeholders})"]
        params: list[Any] = [*candidate_ids]
        if category is not None:
            clauses.append("d.category = ?")
            params.append(category)
        if document_id is not None:
            clauses.append("c.document_id = ?")
            params.append(document_id)

        allowed_rows = conn.execute(
            f"""
            SELECT c.id
            FROM chunks c
            INNER JOIN documents d ON d.id = c.document_id
            WHERE {' AND '.join(clauses)}
            """,
            params,
        ).fetchall()
        allowed = {str(r["id"]) for r in allowed_rows}

        filtered: list[tuple[str, float]] = []
        for cid, dist in ordered:
            if cid in allowed:
                filtered.append((cid, dist))
                if len(filtered) >= result_limit:
                    break
        return filtered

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
                d.title AS document_title, d.category AS document_category
            FROM chunks c
            INNER JOIN documents d ON d.id = c.document_id
            WHERE c.id IN ({placeholders})
            """,
            chunk_ids,
        ).fetchall()
        return {str(r["id"]): r for r in rows}
