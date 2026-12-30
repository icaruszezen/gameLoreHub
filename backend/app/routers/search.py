"""Per-game unified search REST endpoint (POST /api/v1/games/{gameId}/search)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas.search import SearchRequest, SearchResponse
from app.services.search_service import SearchService

router = APIRouter(prefix="/api/v1/games/{game_id}", tags=["search"])


def _get_search_service(request: Request) -> SearchService:
    return request.app.state.search_service


@router.post(
    "/search",
    response_model=SearchResponse,
    summary="单游戏综合检索（剧情 FTS5+向量 RRF 混合检索、可选 Rerank 与以文搜图）",
)
async def search_game(
    game_id: str,
    payload: SearchRequest,
    request: Request,
) -> SearchResponse:
    """Run unified per-game search isolated strictly to a single game's knowledge.db."""
    return await _get_search_service(request).search(game_id, payload)
