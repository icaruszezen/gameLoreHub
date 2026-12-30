"""Database layer exports for GameLoreHub."""

from app.db.game_context import GameContext, GameContextManager, GamePaths, validate_game_id
from app.db.global_db import GameRecord, GlobalDatabase
from app.db.knowledge_schema import KNOWLEDGE_SCHEMA_VERSION, KnowledgeStats

__all__ = [
    "GameContext",
    "GameContextManager",
    "GamePaths",
    "GameRecord",
    "GlobalDatabase",
    "KNOWLEDGE_SCHEMA_VERSION",
    "KnowledgeStats",
    "validate_game_id",
]
