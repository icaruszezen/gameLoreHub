"""Per-game unified search REST endpoint (POST /api/v1/games/{gameId}/search)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas.search import SearchRequest, SearchResponse
from app.services.reference_protocol import ReferenceResolveRequest, ReferenceResolveResponse
from app.services.search_service import SearchService

router = APIRouter(prefix="/api/v1/games/{game_id}", tags=["search"])


def _get_search_service(request: Request) -> SearchService:
    return request.app.state.search_service


@router.post(
    "/search",
    response_model=SearchResponse,
    summary="单游戏综合检索（剧情混合 RAG、实体卡片与关系网联查、以文搜图）",
)
async def search_game(
    game_id: str,
    payload: SearchRequest,
    request: Request,
) -> SearchResponse:
    """Run unified per-game search isolated strictly to a single game's knowledge.db."""
    return await _get_search_service(request).search(game_id, payload)


@router.post(
    "/references/resolve",
    response_model=ReferenceResolveResponse,
    summary="解析站内 gamelore://asset|entity|document/<uuid> 图文引用（严格单游戏隔离）",
)
async def resolve_game_references(
    game_id: str,
    payload: ReferenceResolveRequest,
    request: Request,
) -> ReferenceResolveResponse:
    """Resolve gamelore:// URIs inside text or explicit lists against this game's DB."""
    return await _get_search_service(request).resolve_references(game_id, payload)
