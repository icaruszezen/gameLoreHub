"""Per-game structured entities and entity relations REST endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, status

from app.schemas.entities import (
    EntityBatchUpsertRequest,
    EntityBatchUpsertResponse,
    EntityCreateRequest,
    EntityDetailResponse,
    EntityListResponse,
    EntityRelationResponse,
    EntitySortBy,
    EntityType,
    EntityUpdateRequest,
    RelationBatchUpsertRequest,
    RelationBatchUpsertResponse,
    RelationCreateRequest,
    RelationListResponse,
)
from app.schemas.games import DeleteResultResponse
from app.services.entity_service import EntityService

router = APIRouter(prefix="/api/v1/games/{game_id}", tags=["entities"])


def _get_entity_service(request: Request) -> EntityService:
    return request.app.state.entity_service


@router.get(
    "/entities",
    response_model=EntityListResponse,
    summary="分页列出单游戏内的结构化实体（支持按类型、关键词、势力与目录层级筛选）",
)
async def list_entities(
    game_id: str,
    request: Request,
    entity_type: Annotated[EntityType | None, Query(alias="type")] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    faction: Annotated[str | None, Query(max_length=120)] = None,
    folder_path: Annotated[str | None, Query(alias="folderPath", max_length=300)] = None,
    recursive: Annotated[bool, Query()] = True,
    sort: Annotated[EntitySortBy, Query()] = "updated_desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=500)] = 50,
) -> EntityListResponse:
    """List entities in a single game with folder hierarchy, pagination, and counts."""
    return await _get_entity_service(request).list_entities(
        game_id,
        entity_type=entity_type,
        q=q,
        faction=faction,
        folder_path=folder_path,
        recursive=recursive,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/entities/batch-upsert",
    response_model=EntityBatchUpsertResponse,
    summary="批量创建或幂等更新结构化实体（单次最多 500 条）",
)
async def batch_upsert_entities(
    game_id: str,
    payload: EntityBatchUpsertRequest,
    request: Request,
) -> EntityBatchUpsertResponse:
    """Atomically upsert multiple structured entities within a single game."""
    return await _get_entity_service(request).batch_upsert_entities(game_id, payload)


@router.post(
    "/entities",
    response_model=EntityDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="在指定游戏内创建结构化实体卡片",
)
async def create_entity(
    game_id: str,
    payload: EntityCreateRequest,
    request: Request,
) -> EntityDetailResponse:
    """Create an entity inside the specified game's isolated knowledge.db."""
    return await _get_entity_service(request).create_entity(game_id, payload)


@router.get(
    "/entities/{entity_id}",
    response_model=EntityDetailResponse,
    summary="获取单个实体完整设定、实体关系网与绑定素材列表",
)
async def get_entity(
    game_id: str,
    entity_id: str,
    request: Request,
) -> EntityDetailResponse:
    """Fetch full entity detail including incoming/outgoing relations and bound assets."""
    return await _get_entity_service(request).get_entity(game_id, entity_id)


@router.patch(
    "/entities/{entity_id}",
    response_model=EntityDetailResponse,
    summary="更新单个实体卡片信息",
)
async def update_entity(
    game_id: str,
    entity_id: str,
    payload: EntityUpdateRequest,
    request: Request,
) -> EntityDetailResponse:
    """Partially update an entity card inside the specified game."""
    return await _get_entity_service(request).update_entity(game_id, entity_id, payload)


@router.delete(
    "/entities/{entity_id}",
    response_model=DeleteResultResponse,
    summary="删除单个实体卡片并级联移除其关联关系",
)
async def delete_entity(
    game_id: str,
    entity_id: str,
    request: Request,
) -> DeleteResultResponse:
    """Delete an entity and cascade-remove its relations and asset links."""
    return await _get_entity_service(request).delete_entity(game_id, entity_id)


@router.get(
    "/relations",
    response_model=RelationListResponse,
    summary="分页查询单游戏内的实体有向关系列表",
)
async def list_relations(
    game_id: str,
    request: Request,
    entity_id: Annotated[str | None, Query(alias="entityId", max_length=64)] = None,
    source_entity_id: Annotated[str | None, Query(alias="sourceEntityId", max_length=64)] = None,
    target_entity_id: Annotated[str | None, Query(alias="targetEntityId", max_length=64)] = None,
    relation_type: Annotated[str | None, Query(alias="relationType", max_length=80)] = None,
    stage: Annotated[str | None, Query(max_length=120)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=500)] = 50,
) -> RelationListResponse:
    """List directed relations inside a single game with optional filters and pagination."""
    return await _get_entity_service(request).list_relations(
        game_id,
        entity_id=entity_id,
        source_entity_id=source_entity_id,
        target_entity_id=target_entity_id,
        relation_type=relation_type,
        stage=stage,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/relations/batch-upsert",
    response_model=RelationBatchUpsertResponse,
    summary="批量创建或幂等更新实体关系（支持按 UUID 或实体名称匹配，单次最多 500 条）",
)
async def batch_upsert_relations(
    game_id: str,
    payload: RelationBatchUpsertRequest,
    request: Request,
) -> RelationBatchUpsertResponse:
    """Atomically upsert multiple directed entity relations inside a single game."""
    return await _get_entity_service(request).batch_upsert_relations(game_id, payload)


@router.post(
    "/relations",
    response_model=EntityRelationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="新增单游戏内两个实体之间的有向关系",
)
async def create_relation(
    game_id: str,
    payload: RelationCreateRequest,
    request: Request,
) -> EntityRelationResponse:
    """Create a directed relation between two entities in the same game."""
    return await _get_entity_service(request).create_relation(game_id, payload)


@router.delete(
    "/relations/{relation_id}",
    response_model=DeleteResultResponse,
    summary="删除单条实体关系",
)
async def delete_relation(
    game_id: str,
    relation_id: str,
    request: Request,
) -> DeleteResultResponse:
    """Delete a relation record from the specified game's knowledge.db."""
    return await _get_entity_service(request).delete_relation(game_id, relation_id)
