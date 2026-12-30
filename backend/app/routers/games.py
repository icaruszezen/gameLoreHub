"""Game project CRUD endpoints backed by global.db and per-game physical isolation."""

from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.schemas.games import (
    DeleteResultResponse,
    GameCreateRequest,
    GameListResponse,
    GameResponse,
    GameUpdateRequest,
)
from app.services.game_service import GameService

router = APIRouter(prefix="/api/v1/games", tags=["games"])


def _get_game_service(request: Request) -> GameService:
    return request.app.state.game_service


@router.get(
    "",
    response_model=GameListResponse,
    summary="列出所有游戏项目及基础统计",
)
async def list_games(request: Request) -> GameListResponse:
    """List all registered games with counts and vector index status."""
    return await _get_game_service(request).list_games()


@router.post(
    "",
    response_model=GameResponse,
    status_code=status.HTTP_201_CREATED,
    summary="新建游戏项目并初始化独立目录与知识库",
)
async def create_game(
    payload: GameCreateRequest,
    request: Request,
) -> GameResponse:
    """Create a game project with isolated directory and initialized knowledge.db."""
    return await _get_game_service(request).create_game(payload)


@router.get(
    "/{game_id}",
    response_model=GameResponse,
    summary="获取单个游戏项目详情与统计",
)
async def get_game(game_id: str, request: Request) -> GameResponse:
    """Fetch a single game project by its immutable UUID gameId."""
    return await _get_game_service(request).get_game(game_id)


@router.patch(
    "/{game_id}",
    response_model=GameResponse,
    summary="更新游戏项目基础信息",
)
async def update_game(
    game_id: str,
    payload: GameUpdateRequest,
    request: Request,
) -> GameResponse:
    """Update mutable metadata for an existing game project."""
    return await _get_game_service(request).update_game(game_id, payload)


@router.delete(
    "/{game_id}",
    response_model=DeleteResultResponse,
    summary="删除游戏项目并彻底清理物理目录",
)
async def delete_game(game_id: str, request: Request) -> DeleteResultResponse:
    """Release all handles/tasks, delete data/games/<gameId>/, and unregister the game."""
    return await _get_game_service(request).delete_game(game_id)
