"""Read-only FastMCP server implementing the 5 GameLoreHub MCP tools."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from fastapi import FastAPI
from mcp import types
from mcp.server.fastmcp import FastMCP, Image
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from starlette.routing import Route

from app.config import Settings
from app.db.game_context import validate_game_id
from app.errors import AppError, BadRequestError
from app.schemas.assets import ASSET_ROLES
from app.schemas.entities import (
    ENTITY_TYPES,
    AssetRole,
    EntityDetailResponse,
    EntityType,
)
from app.schemas.search import DocumentCategory, EntitySearchHitResponse, SearchRequest
from app.services.asset_service import AssetService
from app.services.entity_service import EntityService
from app.services.game_service import GameService
from app.services.reference_protocol import ReferenceResolveRequest, build_ref_uri
from app.services.search_service import SearchService
from app.services.text_segmentation import extract_search_terms

logger = logging.getLogger("gamelorehub.mcp")

T = TypeVar("T")

_DOCUMENT_CATEGORIES: tuple[DocumentCategory, ...] = (
    "worldview",
    "main_story",
    "side_quest",
    "dialogue",
    "wiki",
    "other",
)

_READ_ONLY_ANNOTATIONS = types.ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

MCP_ENDPOINT_PATH = "/mcp"


def _build_asset_file_path(game_id: str, asset_id: str) -> str:
    return f"/api/v1/games/{game_id}/assets/{asset_id}/file"


def _build_asset_thumb_path(game_id: str, asset_id: str) -> str:
    return f"/api/v1/games/{game_id}/assets/{asset_id}/thumb"


def _build_transport_security(settings: Settings) -> TransportSecuritySettings:
    """Enable localhost DNS rebinding protection only when bound to loopback outside tests."""
    if settings.env == "test" or settings.host not in ("127.0.0.1", "localhost", "::1"):
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
    )


async def _execute_tool(action: Callable[[], Awaitable[T]]) -> T:
    """Translate domain and validation exceptions into crisp, coded MCP ToolErrors."""
    try:
        return await action()
    except ToolError:
        raise
    except AppError as exc:
        raise ToolError(f"[{exc.code}] {exc.message}") from exc
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else None
        msg = first.get("msg", str(exc)) if isinstance(first, dict) else str(exc)
        raise ToolError(f"[VALIDATION_ERROR] 参数校验失败：{msg}") from exc
    except ValueError as exc:
        raise ToolError(f"[VALIDATION_ERROR] {exc}") from exc
    except Exception as exc:
        logger.exception("Unhandled MCP tool error")
        raise ToolError(f"[INTERNAL_ERROR] MCP 工具执行异常：{exc}") from exc


def _validate_top_k(value: int, *, max_value: int = 50, field_name: str = "topK") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > max_value:
        raise BadRequestError(
            f"{field_name} 必须为 1 到 {max_value} 之间的整数",
            code="INVALID_PARAMETER",
            details={field_name: value},
        )
    return value


def _validate_optional_category(category: str | None) -> DocumentCategory | None:
    if category is None:
        return None
    cleaned = category.strip()
    if not cleaned:
        return None
    if cleaned not in _DOCUMENT_CATEGORIES:
        raise BadRequestError(
            f"非法的 category：{cleaned}，允许值：{', '.join(_DOCUMENT_CATEGORIES)}",
            code="INVALID_CATEGORY",
            details={"category": cleaned},
        )
    return cleaned  # type: ignore[return-value]


def _validate_optional_entity_type(entity_type: str | None) -> EntityType | None:
    if entity_type is None:
        return None
    cleaned = entity_type.strip()
    if not cleaned:
        return None
    if cleaned not in ENTITY_TYPES:
        raise BadRequestError(
            f"非法的实体类型 type：{cleaned}，允许值：{', '.join(ENTITY_TYPES)}",
            code="INVALID_ENTITY_TYPE",
            details={"type": cleaned},
        )
    return cleaned  # type: ignore[return-value]


def _validate_optional_asset_role(asset_role: str | None) -> AssetRole | None:
    if asset_role is None:
        return None
    cleaned = asset_role.strip()
    if not cleaned:
        return None
    if cleaned not in ASSET_ROLES:
        raise BadRequestError(
            f"非法的素材用途 assetRole：{cleaned}，允许值：{', '.join(ASSET_ROLES)}",
            code="INVALID_ASSET_ROLE",
            details={"assetRole": cleaned},
        )
    return cleaned  # type: ignore[return-value]


def _entity_matches_query(detail: EntityDetailResponse, query: str) -> bool:
    """Filter explicit entityIds results when an additional query text is also supplied."""
    cleaned_q = query.strip().casefold()
    if not cleaned_q:
        return True
    terms = extract_search_terms(cleaned_q)
    haystack_parts = [
        detail.name,
        *detail.aliases,
        detail.faction,
        detail.summary,
        detail.personalitySpeech,
        detail.visualAnchor,
        json.dumps(detail.extra, ensure_ascii=False),
        *(r.relationType for r in detail.relations),
        *(r.description for r in detail.relations),
        *(r.otherEntity.name for r in detail.relations),
    ]
    haystack = " ".join(part for part in haystack_parts if part).casefold()
    if cleaned_q in haystack:
        return True
    return any(term in haystack for term in terms)


def _serialize_entity_detail(
    game_id: str,
    detail: EntityDetailResponse,
    *,
    search_hit: EntitySearchHitResponse | None = None,
) -> dict[str, Any]:
    """Serialize a full entity card with relations and bound visual assets for MCP."""
    payload: dict[str, Any] = {
        "entityId": detail.id,
        "refUri": build_ref_uri("entity", detail.id),
        "type": detail.type,
        "name": detail.name,
        "folderPath": detail.folderPath,
        "aliases": detail.aliases,
        "faction": detail.faction,
        "summary": detail.summary,
        "personalitySpeech": detail.personalitySpeech,
        "visualAnchor": detail.visualAnchor,
        "extra": detail.extra,
        "coverAssetId": detail.effectiveCoverAssetId,
        "coverThumbPath": detail.coverThumbUrl,
        "coverFilePath": (
            _build_asset_file_path(game_id, detail.effectiveCoverAssetId)
            if detail.effectiveCoverAssetId
            else None
        ),
        "assetCount": detail.assetCount,
        "relationCount": detail.relationCount,
        "relations": [
            {
                "relationId": rel.id,
                "direction": rel.direction,
                "relationType": rel.relationType,
                "description": rel.description,
                "stage": rel.stage,
                "sourceEntityId": rel.sourceEntityId,
                "sourceEntityName": rel.sourceEntity.name,
                "targetEntityId": rel.targetEntityId,
                "targetEntityName": rel.targetEntity.name,
                "otherEntity": {
                    "entityId": rel.otherEntity.id,
                    "type": rel.otherEntity.type,
                    "name": rel.otherEntity.name,
                    "faction": rel.otherEntity.faction,
                },
            }
            for rel in detail.relations
        ],
        "assets": [
            {
                "assetId": asset.assetId,
                "refUri": build_ref_uri("asset", asset.assetId),
                "originalName": asset.originalName,
                "assetRole": asset.assetRole,
                "note": asset.note,
                "width": asset.width,
                "height": asset.height,
                "mimeType": asset.mimeType,
                "tags": asset.tags,
                "vlmCaption": asset.vlmCaption,
                "vlmCaptionSource": asset.vlmCaptionSource,
                "vlmStatus": asset.vlmStatus,
                "filePath": asset.fileUrl,
                "thumbPath": asset.thumbUrl,
            }
            for asset in detail.assets
        ],
        "createdAt": detail.createdAt,
        "updatedAt": detail.updatedAt,
    }
    if search_hit is not None:
        payload["score"] = search_hit.score
        payload["matchSources"] = list(search_hit.matchSources)
        payload["matchedTerms"] = list(search_hit.matchedTerms)
    return payload


def create_mcp_server(
    *,
    settings: Settings,
    game_service: GameService,
    entity_service: EntityService,
    asset_service: AssetService,
    search_service: SearchService,
) -> FastMCP:
    """Create the stateless, read-only FastMCP server bound to GameLoreHub services."""
    mcp = FastMCP(
        name=settings.app_name,
        instructions=(
            "GameLoreHub 只读多游戏世界观知识库与视觉素材库（DAM）MCP 服务。"
            "不同游戏物理隔离：请先调用 list_games 获取目标游戏的不可变 UUID gameId，"
            "再在 search_lore、get_entities、search_assets、get_asset_preview 中显式传入 gameId。"
        ),
        host=settings.host,
        port=settings.port,
        streamable_http_path=MCP_ENDPOINT_PATH,
        stateless_http=True,
        transport_security=_build_transport_security(settings),
    )

    @mcp.tool(
        name="list_games",
        description=(
            "列出 GameLoreHub 中所有已注册的游戏项目，返回每款游戏的不可变 UUID gameId、"
            "名称、slug、简介、整体画风锚点（artStyleAnchor）以及实体/文档/切片/素材数量与索引状态。"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def list_games() -> dict[str, Any]:
        async def _run() -> dict[str, Any]:
            result = await game_service.list_games()
            return {
                "total": result.total,
                "games": [
                    {
                        "gameId": game.id,
                        "slug": game.slug,
                        "name": game.name,
                        "description": game.description,
                        "artStyleAnchor": game.artStyleAnchor,
                        "coverAssetId": game.coverAssetId,
                        "coverThumbPath": (
                            _build_asset_thumb_path(game.id, game.coverAssetId)
                            if game.coverAssetId
                            else None
                        ),
                        "coverFilePath": (
                            _build_asset_file_path(game.id, game.coverAssetId)
                            if game.coverAssetId
                            else None
                        ),
                        "stats": game.stats.model_dump(mode="json"),
                        "createdAt": game.createdAt,
                        "updatedAt": game.updatedAt,
                    }
                    for game in result.items
                ],
            }

        return await _execute_tool(_run)

    @mcp.tool(
        name="search_lore",
        description=(
            "在指定游戏（gameId）内执行中文 FTS5 + sqlite-vec RRF 混合剧情/世界观检索，"
            "返回最相关的知识切片、出处文档、标题层级（headingPath）与关联实体 ID。"
            "默认 useRerank=True 会遵循全局 Rerank 设置；若向量索引未就绪或维度不匹配，"
            "会自动降级为中文关键词（FTS5）检索并在 meta 中返回明确告警。"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def search_lore(
        gameId: str,
        query: str,
        topK: int = 8,
        category: str | None = None,
        useRerank: bool = True,
    ) -> dict[str, Any]:
        async def _run() -> dict[str, Any]:
            safe_game_id = validate_game_id(gameId)
            safe_top_k = _validate_top_k(topK, max_value=50, field_name="topK")
            safe_category = _validate_optional_category(category)
            # useRerank=True honors global Rerank toggle cleanly without spurious warnings;
            # useRerank=False explicitly bypasses Rerank even when globally enabled.
            effective_rerank: bool | None = None if useRerank else False

            request = SearchRequest(
                query=query,
                mode="lore",
                topK=safe_top_k,
                category=safe_category,
                useRerank=effective_rerank,
            )
            response = await search_service.search(safe_game_id, request)
            all_ref_asset_ids = list(
                dict.fromkeys(
                    aid for hit in response.lore for aid in hit.referencedAssetIds
                )
            )
            referenced_assets: list[dict[str, Any]] = []
            if all_ref_asset_ids:
                resolved = await search_service.resolve_references(
                    safe_game_id,
                    ReferenceResolveRequest(
                        uris=[build_ref_uri("asset", aid) for aid in all_ref_asset_ids]
                    ),
                )
                referenced_assets = [
                    {
                        "assetId": item.assetId,
                        "refUri": item.uri,
                        "originalName": item.originalName,
                        "mimeType": item.mimeType,
                        "width": item.width,
                        "height": item.height,
                        "tags": item.tags,
                        "vlmCaption": item.vlmCaption,
                        "vlmCaptionSource": item.vlmCaptionSource,
                        "filePath": item.fileUrl,
                        "thumbPath": item.thumbUrl,
                    }
                    for item in resolved.assets
                ]
            return {
                "gameId": safe_game_id,
                "query": response.query,
                "topK": safe_top_k,
                "category": safe_category,
                "total": len(response.lore),
                "items": [
                    {
                        "chunkId": hit.chunkId,
                        "documentId": hit.documentId,
                        "documentRefUri": build_ref_uri("document", hit.documentId),
                        "documentTitle": hit.documentTitle,
                        "documentCategory": hit.documentCategory,
                        "seqIndex": hit.seqIndex,
                        "headingPath": hit.headingPath,
                        "content": hit.content,
                        "charCount": hit.charCount,
                        "tokenEstimate": hit.tokenEstimate,
                        "linkedEntityIds": hit.linkedEntityIds,
                        "referencedAssetIds": hit.referencedAssetIds,
                        "isManualEdited": hit.isManualEdited,
                        "score": hit.score,
                        "rrfScore": hit.rrfScore,
                        "rerankScore": hit.rerankScore,
                        "vectorRank": hit.vectorRank,
                        "vectorScore": hit.vectorScore,
                        "ftsRank": hit.ftsRank,
                        "ftsScore": hit.ftsScore,
                        "matchedTerms": hit.matchedTerms,
                    }
                    for hit in response.lore
                ],
                "referencedAssets": referenced_assets,
                "meta": {
                    "usedRerank": response.meta.usedRerank,
                    "usedVector": response.meta.usedVector,
                    "usedFts": response.meta.usedFts,
                    "degradedToFts": response.meta.degradedToFts,
                    "embeddingMismatch": response.meta.embeddingMismatch,
                    "indexStatus": response.meta.indexStatus,
                    "indexMismatchReason": response.meta.indexMismatchReason,
                    "embeddingModel": response.meta.embeddingModel,
                    "embeddingProtocol": response.meta.embeddingProtocol,
                    "embeddingDim": response.meta.embeddingDim,
                    "globalEmbeddingDim": response.meta.globalEmbeddingDim,
                    "indexedChunkCount": response.meta.indexedChunkCount,
                    "totalChunkCount": response.meta.totalChunkCount,
                    "warning": response.meta.loreWarning or response.meta.warning,
                },
            }

        return await _execute_tool(_run)

    @mcp.tool(
        name="get_entities",
        description=(
            "查询指定游戏（gameId）中的角色、场景、道具、势力或概念完整设定卡片、"
            "完整人物关系网以及绑定的视觉素材清单（含 assetId、assetRole、tags、vlmCaption "
            "与原图 API 相对路径 filePath）。支持按 entityIds 精确查、"
            "按 query 智能检索（支持中文分词、别名、视觉锚点与 1 跳关系联查）或按 type 列举。"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def get_entities(
        gameId: str,
        query: str | None = None,
        type: str | None = None,
        entityIds: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        async def _run() -> dict[str, Any]:
            safe_game_id = validate_game_id(gameId)
            safe_type = _validate_optional_entity_type(type)
            safe_limit = _validate_top_k(limit, max_value=100, field_name="limit")
            cleaned_query = query.strip() if isinstance(query, str) and query.strip() else None

            if entityIds is not None:
                if len(entityIds) > 100:
                    raise BadRequestError(
                        "entityIds 单次最多查询 100 个实体",
                        code="TOO_MANY_ENTITY_IDS",
                        details={"count": len(entityIds)},
                    )
                details, matched_total, missing_ids = await entity_service.get_entities_detail(
                    safe_game_id,
                    entity_ids=entityIds,
                    entity_type=safe_type,
                    limit=100 if cleaned_query else safe_limit,
                )
                if cleaned_query is not None:
                    filtered = [d for d in details if _entity_matches_query(d, cleaned_query)]
                    matched_total = len(filtered)
                    details = filtered[:safe_limit]

                items = [_serialize_entity_detail(safe_game_id, d) for d in details]
                return {
                    "gameId": safe_game_id,
                    "query": cleaned_query,
                    "type": safe_type,
                    "limit": safe_limit,
                    "total": matched_total,
                    "returned": len(items),
                    "truncated": matched_total > len(items),
                    "missingEntityIds": missing_ids,
                    "items": items,
                }

            if cleaned_query is not None:
                search_res = await search_service.search(
                    safe_game_id,
                    SearchRequest(
                        query=cleaned_query,
                        mode="entities",
                        topK=100,
                        entityType=safe_type,
                    ),
                )
                matched_total = len(search_res.entities)
                top_hits = search_res.entities[:safe_limit]
                if not top_hits:
                    return {
                        "gameId": safe_game_id,
                        "query": cleaned_query,
                        "type": safe_type,
                        "limit": safe_limit,
                        "total": 0,
                        "returned": 0,
                        "truncated": False,
                        "missingEntityIds": [],
                        "items": [],
                    }

                ordered_ids = [hit.entity.id for hit in top_hits]
                hits_by_id = {hit.entity.id: hit for hit in top_hits}
                details, _, _ = await entity_service.get_entities_detail(
                    safe_game_id,
                    entity_ids=ordered_ids,
                    limit=safe_limit,
                )
                items = [
                    _serialize_entity_detail(
                        safe_game_id,
                        detail,
                        search_hit=hits_by_id.get(detail.id),
                    )
                    for detail in details
                ]
                return {
                    "gameId": safe_game_id,
                    "query": cleaned_query,
                    "type": safe_type,
                    "limit": safe_limit,
                    "total": matched_total,
                    "returned": len(items),
                    "truncated": matched_total > len(items),
                    "missingEntityIds": [],
                    "items": items,
                }

            details, matched_total, _ = await entity_service.get_entities_detail(
                safe_game_id,
                entity_ids=None,
                entity_type=safe_type,
                limit=safe_limit,
            )
            items = [_serialize_entity_detail(safe_game_id, d) for d in details]
            return {
                "gameId": safe_game_id,
                "query": None,
                "type": safe_type,
                "limit": safe_limit,
                "total": matched_total,
                "returned": len(items),
                "truncated": matched_total > len(items),
                "missingEntityIds": [],
                "items": items,
            }

        return await _execute_tool(_run)

    @mcp.tool(
        name="search_assets",
        description=(
            "在指定游戏（gameId）内按画面描述执行以文搜图，并支持按 entityId 与 assetRole 过滤。"
            "返回最匹配的 assetId、分辨率、标签、vlmCaption、关联实体列表以及原图下载相对路径 "
            "/api/v1/games/{gameId}/assets/{assetId}/file。若全局启用了多模态 Rerank，"
            "默认 useRerank=True 会对候选视觉素材执行图文精排；若向量索引未就绪、未配置 Embedding "
            "或发生向量空间不一致，会显式降级为画面描述/标签/关联实体文本匹配并在 meta 中标明原因。"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def search_assets(
        gameId: str,
        query: str,
        topK: int = 8,
        entityId: str | None = None,
        assetRole: str | None = None,
        useRerank: bool = True,
    ) -> dict[str, Any]:
        async def _run() -> dict[str, Any]:
            safe_game_id = validate_game_id(gameId)
            safe_top_k = _validate_top_k(topK, max_value=50, field_name="topK")
            safe_role = _validate_optional_asset_role(assetRole)
            cleaned_entity_id = (
                entityId.strip() if isinstance(entityId, str) and entityId.strip() else None
            )
            effective_rerank: bool | None = None if useRerank else False

            outcome = await search_service.search_assets_with_fallback(
                safe_game_id,
                query=query,
                top_k=safe_top_k,
                entity_id=cleaned_entity_id,
                asset_role=safe_role,
                use_rerank=effective_rerank,
                warning_prefix="已",
            )
            return {
                "gameId": safe_game_id,
                "query": query.strip(),
                "topK": safe_top_k,
                "entityId": cleaned_entity_id,
                "assetRole": safe_role,
                "total": len(outcome.hits),
                "items": [
                    {
                        "assetId": hit.asset.id,
                        "refUri": build_ref_uri("asset", hit.asset.id),
                        "originalName": hit.asset.originalName,
                        "width": hit.asset.width,
                        "height": hit.asset.height,
                        "mimeType": hit.asset.mimeType,
                        "fileSize": hit.asset.fileSize,
                        "tags": hit.asset.tags,
                        "vlmCaption": hit.asset.vlmCaption,
                        "vlmCaptionSource": hit.asset.vlmCaptionSource,
                        "vlmStatus": hit.asset.vlmStatus,
                        "score": hit.score,
                        "distance": hit.distance,
                        "rerankScore": hit.rerankScore,
                        "matchMode": hit.matchMode,
                        "matchedTerms": hit.matchedTerms,
                        "filePath": hit.asset.fileUrl,
                        "thumbPath": hit.asset.thumbUrl,
                        "entities": [
                            {
                                "entityId": binding.entityId,
                                "entityName": binding.entity.name,
                                "entityType": binding.entity.type,
                                "assetRole": binding.assetRole,
                                "note": binding.note,
                            }
                            for binding in hit.asset.entities
                        ],
                    }
                    for hit in outcome.hits
                ],
                "meta": {
                    "usedVector": outcome.used_vector,
                    "usedRerank": outcome.used_rerank,
                    "degradedToLexical": outcome.degraded_to_lexical,
                    "embeddingMismatch": outcome.embedding_mismatch,
                    "indexStatus": outcome.index_status,
                    "indexMismatchReason": outcome.mismatch_reason,
                    "embeddingModel": outcome.embedding_model,
                    "embeddingProtocol": outcome.embedding_protocol,
                    "embeddingDim": outcome.embedding_dim,
                    "globalEmbeddingDim": outcome.global_embedding_dim,
                    "indexedAssetCount": outcome.indexed_asset_count,
                    "totalAssetCount": outcome.total_asset_count,
                    "warning": outcome.warning,
                },
            }

        return await _execute_tool(_run)

    @mcp.tool(
        name="get_asset_preview",
        description=(
            "返回指定游戏（gameId）中单张图片素材（assetId）的 400px WebP 缩略图 MCP Image 块，"
            "并附带紧凑的素材元数据文本（含原图路径 filePath、尺寸、vlmCaption、tags 与关联实体），"
            "供多模态外部 Agent 直接核对画面细节而无需拉取超大原图。"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
        structured_output=False,
    )
    async def get_asset_preview(
        gameId: str,
        assetId: str,
    ) -> list[types.ContentBlock]:
        async def _run() -> list[types.ContentBlock]:
            safe_game_id = validate_game_id(gameId)
            detail = await asset_service.get_asset(safe_game_id, assetId)
            thumb_target = await asset_service.resolve_asset_binary(
                safe_game_id,
                detail.id,
                thumb=True,
            )
            thumb_bytes = await asyncio.to_thread(thumb_target.path.read_bytes)

            metadata = {
                "gameId": safe_game_id,
                "assetId": detail.id,
                "refUri": build_ref_uri("asset", detail.id),
                "originalName": detail.originalName,
                "width": detail.width,
                "height": detail.height,
                "mimeType": detail.mimeType,
                "thumbMimeType": thumb_target.media_type,
                "thumbSizeBytes": len(thumb_bytes),
                "filePath": detail.fileUrl,
                "thumbPath": detail.thumbUrl,
                "tags": detail.tags,
                "vlmCaption": detail.vlmCaption,
                "vlmCaptionSource": detail.vlmCaptionSource,
                "vlmStatus": detail.vlmStatus,
                "entities": [
                    {
                        "entityId": binding.entityId,
                        "entityName": binding.entity.name,
                        "entityType": binding.entity.type,
                        "assetRole": binding.assetRole,
                        "note": binding.note,
                    }
                    for binding in detail.entities
                ],
            }
            return [
                Image(data=thumb_bytes, format="webp").to_image_content(),
                types.TextContent(
                    type="text",
                    text=json.dumps(metadata, ensure_ascii=False),
                ),
            ]

        return await _execute_tool(_run)

    return mcp


def mount_mcp_routes(app: FastAPI, mcp_server: FastMCP) -> None:
    """Mount FastMCP Streamable HTTP directly on /mcp and /mcp/ without 307 redirects."""
    mcp_starlette_app = mcp_server.streamable_http_app()
    asgi_endpoint = None
    for route in mcp_starlette_app.routes:
        if isinstance(route, Route) and route.path == MCP_ENDPOINT_PATH:
            asgi_endpoint = route.app
            break
    if asgi_endpoint is None:
        raise RuntimeError(f"FastMCP streamable_http_app 未注册 {MCP_ENDPOINT_PATH} 路由")

    app.router.routes.append(
        Route(MCP_ENDPOINT_PATH, endpoint=asgi_endpoint, include_in_schema=False)
    )
    app.router.routes.append(
        Route(f"{MCP_ENDPOINT_PATH}/", endpoint=asgi_endpoint, include_in_schema=False)
    )

