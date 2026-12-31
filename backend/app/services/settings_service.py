"""Global model settings and UI preferences persistence service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db.global_db import GlobalDatabase
from app.schemas.settings import (
    EmbeddingConfigResponse,
    EmbeddingProtocol,
    ModelSettingsResponse,
    ModelSettingsUpdateRequest,
    PreferencesResponse,
    PreferencesUpdateRequest,
    RerankConfigResponse,
    RerankProtocol,
    ThemeMode,
    VlmConfigResponse,
)

MODELS_SETTING_KEY = "models"
PREFERENCES_SETTING_KEY = "preferences"


@dataclass(slots=True)
class RawEmbeddingConfig:
    """Internal unmasked Embedding configuration."""

    protocol: EmbeddingProtocol = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    dimensions: int | None = None
    concurrency: int = 8


@dataclass(slots=True)
class RawVlmConfig:
    """Internal unmasked VLM configuration."""

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    concurrency: int = 2


@dataclass(slots=True)
class RawRerankConfig:
    """Internal unmasked Rerank configuration."""

    enabled: bool = False
    protocol: RerankProtocol = "standard"
    base_url: str = ""
    api_key: str = ""
    model: str = ""


@dataclass(slots=True)
class RawModelsConfig:
    """Full internal unmasked model configuration stored in global.db."""

    embedding: RawEmbeddingConfig
    vlm: RawVlmConfig
    rerank: RawRerankConfig
    updated_at: str | None = None


def mask_api_key(secret: str) -> str:
    """Mask an API key for safe display without revealing the full credential."""
    cleaned = secret.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:3]}***{cleaned[-4:]}"


def _default_models_dict() -> dict[str, Any]:
    return {
        "embedding": {
            "protocol": "openai_compatible",
            "baseUrl": "",
            "apiKey": "",
            "model": "",
            "dimensions": None,
            "concurrency": 8,
        },
        "vlm": {
            "baseUrl": "",
            "apiKey": "",
            "model": "",
            "concurrency": 2,
        },
        "rerank": {
            "enabled": False,
            "protocol": "standard",
            "baseUrl": "",
            "apiKey": "",
            "model": "",
        },
    }


def _merge_with_defaults(raw: dict[str, Any] | None) -> dict[str, Any]:
    merged = _default_models_dict()
    if not isinstance(raw, dict):
        return merged

    for section in ("embedding", "vlm", "rerank"):
        section_data = raw.get(section)
        if isinstance(section_data, dict):
            merged[section].update(section_data)
    return merged


class SettingsService:
    """Reads and writes global model configurations and UI preferences in global.db."""

    def __init__(self, global_db: GlobalDatabase) -> None:
        self._global_db = global_db

    async def get_raw_models_config(self) -> RawModelsConfig:
        """Return unmasked model configuration for internal service use."""
        stored, updated_at = await self._global_db.get_setting(MODELS_SETTING_KEY)
        data = _merge_with_defaults(stored)
        emb = data["embedding"]
        vlm = data["vlm"]
        rerank = data["rerank"]

        raw_dim = emb.get("dimensions")
        dimensions = int(raw_dim) if isinstance(raw_dim, int) and raw_dim > 0 else None

        raw_emb_proto = emb.get("protocol")
        emb_protocol: EmbeddingProtocol = (
            raw_emb_proto
            if raw_emb_proto in ("openai_compatible", "vllm_multimodal")
            else "openai_compatible"
        )
        raw_emb_conc = emb.get("concurrency")
        emb_concurrency = (
            int(raw_emb_conc)
            if isinstance(raw_emb_conc, int) and 1 <= raw_emb_conc <= 16
            else 8
        )

        raw_conc = vlm.get("concurrency")
        concurrency = int(raw_conc) if isinstance(raw_conc, int) and 1 <= raw_conc <= 16 else 2

        raw_rerank_proto = rerank.get("protocol")
        rerank_protocol: RerankProtocol = (
            raw_rerank_proto
            if raw_rerank_proto in ("standard", "vllm_multimodal")
            else "standard"
        )

        return RawModelsConfig(
            embedding=RawEmbeddingConfig(
                protocol=emb_protocol,
                base_url=str(emb.get("baseUrl") or ""),
                api_key=str(emb.get("apiKey") or ""),
                model=str(emb.get("model") or ""),
                dimensions=dimensions,
                concurrency=emb_concurrency,
            ),
            vlm=RawVlmConfig(
                base_url=str(vlm.get("baseUrl") or ""),
                api_key=str(vlm.get("apiKey") or ""),
                model=str(vlm.get("model") or ""),
                concurrency=concurrency,
            ),
            rerank=RawRerankConfig(
                enabled=bool(rerank.get("enabled", False)),
                protocol=rerank_protocol,
                base_url=str(rerank.get("baseUrl") or ""),
                api_key=str(rerank.get("apiKey") or ""),
                model=str(rerank.get("model") or ""),
            ),
            updated_at=updated_at,
        )

    async def get_models_settings(self) -> ModelSettingsResponse:
        """Return API-safe masked model settings."""
        raw = await self.get_raw_models_config()
        return self._to_response(raw)

    async def update_models_settings(
        self,
        payload: ModelSettingsUpdateRequest,
    ) -> ModelSettingsResponse:
        """Persist updated model settings while preserving omitted API keys."""
        stored, _ = await self._global_db.get_setting(MODELS_SETTING_KEY)
        merged = _merge_with_defaults(stored)

        if payload.embedding is not None:
            current = merged["embedding"]
            api_key = (
                current["apiKey"]
                if payload.embedding.apiKey is None
                else payload.embedding.apiKey
            )
            merged["embedding"] = {
                "protocol": payload.embedding.protocol,
                "baseUrl": payload.embedding.baseUrl,
                "apiKey": api_key,
                "model": payload.embedding.model,
                "dimensions": payload.embedding.dimensions,
                "concurrency": payload.embedding.concurrency,
            }

        if payload.vlm is not None:
            current = merged["vlm"]
            api_key = (
                current["apiKey"]
                if payload.vlm.apiKey is None
                else payload.vlm.apiKey
            )
            merged["vlm"] = {
                "baseUrl": payload.vlm.baseUrl,
                "apiKey": api_key,
                "model": payload.vlm.model,
                "concurrency": payload.vlm.concurrency,
            }

        if payload.rerank is not None:
            current = merged["rerank"]
            api_key = (
                current["apiKey"]
                if payload.rerank.apiKey is None
                else payload.rerank.apiKey
            )
            merged["rerank"] = {
                "enabled": payload.rerank.enabled,
                "protocol": payload.rerank.protocol,
                "baseUrl": payload.rerank.baseUrl,
                "apiKey": api_key,
                "model": payload.rerank.model,
            }

        await self._global_db.set_setting(MODELS_SETTING_KEY, merged)
        return await self.get_models_settings()

    async def get_preferences(self) -> PreferencesResponse:
        """Return saved UI preferences (defaults to light theme)."""
        stored, updated_at = await self._global_db.get_setting(PREFERENCES_SETTING_KEY)
        theme: ThemeMode = "light"
        if isinstance(stored, dict) and stored.get("theme") in ("light", "dark"):
            theme = stored["theme"]
        return PreferencesResponse(theme=theme, updatedAt=updated_at)

    async def update_preferences(
        self,
        payload: PreferencesUpdateRequest,
    ) -> PreferencesResponse:
        """Persist UI preferences to global.db."""
        updated_at = await self._global_db.set_setting(
            PREFERENCES_SETTING_KEY,
            {"theme": payload.theme},
        )
        return PreferencesResponse(theme=payload.theme, updatedAt=updated_at)

    @staticmethod
    def _to_response(raw: RawModelsConfig) -> ModelSettingsResponse:
        emb = raw.embedding
        vlm = raw.vlm
        rerank = raw.rerank
        return ModelSettingsResponse(
            embedding=EmbeddingConfigResponse(
                protocol=emb.protocol,
                baseUrl=emb.base_url,
                model=emb.model,
                dimensions=emb.dimensions,
                concurrency=emb.concurrency,
                apiKeyMasked=mask_api_key(emb.api_key),
                hasApiKey=bool(emb.api_key),
                isConfigured=bool(emb.base_url and emb.model),
            ),
            vlm=VlmConfigResponse(
                baseUrl=vlm.base_url,
                model=vlm.model,
                concurrency=vlm.concurrency,
                apiKeyMasked=mask_api_key(vlm.api_key),
                hasApiKey=bool(vlm.api_key),
                isConfigured=bool(vlm.base_url and vlm.model),
            ),
            rerank=RerankConfigResponse(
                enabled=rerank.enabled,
                protocol=rerank.protocol,
                baseUrl=rerank.base_url,
                model=rerank.model,
                apiKeyMasked=mask_api_key(rerank.api_key),
                hasApiKey=bool(rerank.api_key),
                isConfigured=bool(rerank.base_url and rerank.model),
            ),
            updatedAt=raw.updated_at,
        )
