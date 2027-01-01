"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Runtime settings for the GameLoreHub backend."""

    model_config = SettingsConfigDict(
        env_prefix="GAMELORE_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "GameLoreHub"
    env: Literal["development", "production", "test"] = "development"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    data_dir: Path = PROJECT_ROOT / "data"
    frontend_dist_dir: Path = PROJECT_ROOT / "frontend" / "dist"
    max_asset_size_mb: int = 50
    max_document_size_mb: int = 50
    max_assets_per_upload_batch: int = 100
    max_documents_per_upload_batch: int = 100
    asset_thumb_max_edge: int = 400
    access_token: str = ""
    mcp_allowed_hosts: list[str] = []
    mcp_allowed_origins: list[str] = []
    cors_origins: list[str] = [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]

    @property
    def max_asset_size_bytes(self) -> int:
        return self.max_asset_size_mb * 1024 * 1024

    @property
    def max_document_size_bytes(self) -> int:
        return self.max_document_size_mb * 1024 * 1024

    @field_validator("max_asset_size_mb")
    @classmethod
    def _validate_max_asset_size_mb(cls, value: int) -> int:
        if value < 1 or value > 500:
            raise ValueError("max_asset_size_mb 必须在 1 到 500 之间")
        return value

    @field_validator("max_document_size_mb")
    @classmethod
    def _validate_max_document_size_mb(cls, value: int) -> int:
        if value < 1 or value > 500:
            raise ValueError("max_document_size_mb 必须在 1 到 500 之间")
        return value

    @field_validator("max_assets_per_upload_batch", "max_documents_per_upload_batch")
    @classmethod
    def _validate_upload_batch_limit(cls, value: int) -> int:
        if value < 1 or value > 500:
            raise ValueError("单次批量上传文件上限必须在 1 到 500 之间")
        return value

    @field_validator("asset_thumb_max_edge")
    @classmethod
    def _validate_asset_thumb_max_edge(cls, value: int) -> int:
        if value < 64 or value > 2048:
            raise ValueError("asset_thumb_max_edge 必须在 64 到 2048 之间")
        return value

    @field_validator("data_dir", "frontend_dist_dir", mode="before")
    @classmethod
    def _resolve_project_relative_path(cls, value: str | Path) -> Path:
        path = Path(value)
        if not path.is_absolute():
            return (PROJECT_ROOT / path).resolve()
        return path.resolve()

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        return str(value).strip().upper()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return Settings()
