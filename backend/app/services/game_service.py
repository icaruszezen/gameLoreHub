"""Game project lifecycle orchestration across global.db and GameContextManager."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from typing import Any

from app.db.game_context import GameContextManager, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.knowledge_schema import evaluate_vector_index_status
from app.db.sqlite_utils import utc_now_iso
from app.errors import BadRequestError, NotFoundError
from app.schemas.entities import UUID_LOWER_RE
from app.schemas.games import (
    DeleteResultResponse,
    GameCreateRequest,
    GameListResponse,
    GameResponse,
    GameStatsResponse,
    GameUpdateRequest,
)
from app.schemas.settings import EmbeddingProtocol
from app.services.settings_service import RawEmbeddingConfig, SettingsService

logger = logging.getLogger("gamelorehub.game_service")


class GameService:
    """Coordinates game project registry entries with physically isolated game storage."""

    def __init__(
        self,
        *,
        global_db: GlobalDatabase,
        context_manager: GameContextManager,
        settings_service: SettingsService,
    ) -> None:
        self._global_db = global_db
        self._context_manager = context_manager
        self._settings_service = settings_service

    async def list_games(self) -> GameListResponse:
        """List all registered games along with per-game knowledge stats."""
        records = await self._global_db.list_games()
        raw_models = await self._settings_service.get_raw_models_config()

        items: list[GameResponse] = []
        for record in records:
            stats = await self._collect_game_stats(
                record.id,
                global_embedding=raw_models.embedding,
            )
            items.append(self._to_response(record, stats))
        return GameListResponse(items=items, total=len(items))

    async def create_game(self, payload: GameCreateRequest) -> GameResponse:
        """Create a new game registry record and initialize its isolated directory & DB."""
        game_id = str(uuid.uuid4())
        now = utc_now_iso()
        record = GameRecord(
            id=game_id,
            slug=payload.slug,
            name=payload.name,
            description=payload.description,
            art_style_anchor=payload.artStyleAnchor,
            cover_asset_id=None,
            created_at=now,
            updated_at=now,
        )

        raw_models = await self._settings_service.get_raw_models_config()
        global_dim = raw_models.embedding.dimensions
        global_model = raw_models.embedding.model or None
        global_protocol = raw_models.embedding.protocol

        # Register first so slug uniqueness conflicts fail cleanly before creating files.
        await self._global_db.insert_game(record)
        try:
            await self._context_manager.create_game_storage(
                game_id=game_id,
                game_name=record.name,
                embedding_model=global_model,
                embedding_dim=global_dim,
                embedding_protocol=global_protocol,
            )
        except Exception:
            await self._global_db.delete_game(game_id)
            raise

        stats = await self._collect_game_stats(
            game_id,
            global_embedding=raw_models.embedding,
        )
        return self._to_response(record, stats)

    async def get_game(self, game_id: str) -> GameResponse:
        """Fetch a single game project and its per-game stats."""
        safe_id = validate_game_id(game_id)
        record = await self._global_db.get_game(safe_id)
        if record is None:
            raise NotFoundError(
                f"未找到游戏项目：{safe_id}",
                code="GAME_NOT_FOUND",
                details={"gameId": safe_id},
            )
        raw_models = await self._settings_service.get_raw_models_config()
        stats = await self._collect_game_stats(
            safe_id,
            global_embedding=raw_models.embedding,
        )
        return self._to_response(record, stats)

    async def update_game(
        self,
        game_id: str,
        payload: GameUpdateRequest,
    ) -> GameResponse:
        """Update game metadata in global.db and keep knowledge.db meta.game_name in sync."""
        safe_id = validate_game_id(game_id)
        updates: dict[str, Any] = {}
        fields_set = payload.model_fields_set

        if "name" in fields_set and payload.name is not None:
            updates["name"] = payload.name
        if "slug" in fields_set:
            updates["slug"] = payload.slug
        if "description" in fields_set and payload.description is not None:
            updates["description"] = payload.description
        if "artStyleAnchor" in fields_set and payload.artStyleAnchor is not None:
            updates["art_style_anchor"] = payload.artStyleAnchor
        if "coverAssetId" in fields_set:
            if payload.coverAssetId is not None:
                if not UUID_LOWER_RE.fullmatch(payload.coverAssetId):
                    raise BadRequestError(
                        "非法的 coverAssetId 格式，必须为标准小写 UUID",
                        code="INVALID_ASSET_ID",
                        details={"coverAssetId": payload.coverAssetId},
                    )
                existing_record = await self._global_db.get_game(safe_id)
                if existing_record is None:
                    raise NotFoundError(
                        f"未找到游戏项目：{safe_id}",
                        code="GAME_NOT_FOUND",
                        details={"gameId": safe_id},
                    )
                ctx = await self._context_manager.get_context(safe_id)
                target_cover_id = payload.coverAssetId

                def _verify_cover_exists(conn: sqlite3.Connection) -> None:
                    row = conn.execute(
                        "SELECT 1 FROM assets WHERE id = ?",
                        (target_cover_id,),
                    ).fetchone()
                    if row is None:
                        raise NotFoundError(
                            f"未找到指定的游戏封面素材：{target_cover_id}",
                            code="ASSET_NOT_FOUND",
                            details={"gameId": safe_id, "assetId": target_cover_id},
                        )

                await ctx.run_read(_verify_cover_exists)
            updates["cover_asset_id"] = payload.coverAssetId

        record = await self._global_db.update_game(safe_id, updates)
        if record is None:
            raise NotFoundError(
                f"未找到游戏项目：{safe_id}",
                code="GAME_NOT_FOUND",
                details={"gameId": safe_id},
            )

        if "name" in updates and self._context_manager.storage_exists(safe_id):
            try:
                ctx = await self._context_manager.get_context(safe_id)
                await ctx.update_game_name_meta(record.name)
            except Exception as exc:
                logger.warning("Failed to sync meta.game_name for game %s: %s", safe_id, exc)

        raw_models = await self._settings_service.get_raw_models_config()
        stats = await self._collect_game_stats(
            safe_id,
            global_embedding=raw_models.embedding,
        )
        return self._to_response(record, stats)

    async def delete_game(self, game_id: str) -> DeleteResultResponse:
        """Release all handles/tasks, remove data/games/<gameId>/, and unregister from global.db."""
        safe_id = validate_game_id(game_id)
        record = await self._global_db.get_game(safe_id)
        if record is None:
            raise NotFoundError(
                f"未找到游戏项目：{safe_id}",
                code="GAME_NOT_FOUND",
                details={"gameId": safe_id},
            )

        # Delete storage first: if OS removal fails, registry stays visible for retry.
        await self._context_manager.delete_game_storage(safe_id)
        await self._global_db.delete_game(safe_id)
        return DeleteResultResponse(deleted=True, id=safe_id)

    async def _collect_game_stats(
        self,
        game_id: str,
        *,
        global_embedding: RawEmbeddingConfig,
    ) -> GameStatsResponse:
        global_dim = global_embedding.dimensions
        global_model = global_embedding.model.strip() or None
        global_protocol: EmbeddingProtocol | None = (
            global_embedding.protocol if global_model else None
        )

        if not self._context_manager.storage_exists(game_id):
            return GameStatsResponse(
                storageReady=False,
                indexStatus="missing",
                globalEmbeddingDim=global_dim,
                globalEmbeddingModel=global_model,
                globalEmbeddingProtocol=global_protocol,
            )

        try:
            ctx = await self._context_manager.get_context(game_id)
            raw_stats = await ctx.read_stats()
        except Exception as exc:
            logger.warning("Degraded stats read for game %s: %s", game_id, exc)
            return GameStatsResponse(
                storageReady=False,
                indexStatus="missing",
                globalEmbeddingDim=global_dim,
                globalEmbeddingModel=global_model,
                globalEmbeddingProtocol=global_protocol,
            )

        evaluation = evaluate_vector_index_status(
            raw_stats,
            global_dim=global_dim,
            global_model=global_model,
            global_protocol=global_protocol,
        )

        return GameStatsResponse(
            entityCount=raw_stats.entity_count,
            documentCount=raw_stats.document_count,
            chunkCount=raw_stats.chunk_count,
            assetCount=raw_stats.asset_count,
            storageReady=True,
            indexStatus=evaluation.index_status,
            indexMismatchReason=evaluation.mismatch_reason,
            embeddingModel=raw_stats.embedding_model,
            embeddingProtocol=evaluation.effective_game_protocol,
            embeddingDim=raw_stats.embedding_dim,
            globalEmbeddingDim=global_dim,
            globalEmbeddingModel=global_model,
            globalEmbeddingProtocol=global_protocol,
        )

    @staticmethod
    def _to_response(record: GameRecord, stats: GameStatsResponse) -> GameResponse:
        return GameResponse(
            id=record.id,
            slug=record.slug,
            name=record.name,
            description=record.description,
            artStyleAnchor=record.art_style_anchor,
            coverAssetId=record.cover_asset_id,
            createdAt=record.created_at,
            updatedAt=record.updated_at,
            stats=stats,
        )
