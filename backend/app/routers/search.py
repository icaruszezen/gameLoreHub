"""Per-game unified search REST endpoint (POST /api/v1/games/{gameId}/search)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas.search import SearchRequest, SearchResponse
from app.services.asset_vector_service import AssetVectorService

router = APIRouter(prefix="/api/v1/games/{game_id}", tags=["search"])


def _get_asset_vector_service(request: Request) -> AssetVectorService:
    return request.app.state.asset_vector_service


@router.post(
    "/search",
    response_model=SearchResponse,
    summary="单游戏综合检索（本期完整支持 mode=assets 以文搜图向量检索与结构化过滤）",
)
async def search_game(
    game_id: str,
    payload: SearchRequest,
    request: Request,
) -> SearchResponse:
    """Run unified per-game search isolated strictly to a single game's knowledge.db."""
    return await _get_asset_vector_service(request).search(game_id, payload)
