"""Pydantic schemas for global model settings, UI preferences, and model probes."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ModelTestTarget = Literal["embedding", "vlm", "rerank"]
EmbeddingProtocol = Literal["openai_compatible", "vllm_multimodal"]
RerankProtocol = Literal["standard", "vllm_multimodal"]
ModelProtocolOverride = Literal["openai_compatible", "vllm_multimodal", "standard"]
ThemeMode = Literal["light", "dark"]


def normalize_base_url(value: str) -> str:
    """Validate and normalize an optional HTTP(S) base URL."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("baseUrl 必须是以 http:// 或 https:// 开头的合法地址")
    return cleaned.rstrip("/")


def normalize_url_origin(value: str) -> tuple[str, str, int] | None:
    """Return canonical (scheme, lower_host, effective_port) for an HTTP(S) URL, or None."""
    cleaned = value.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    host = parsed.hostname.lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError:
        return None
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, host, effective_port)


class EmbeddingConfigInput(BaseModel):
    """Writable OpenAI-compatible or vLLM multimodal embedding model configuration."""

    model_config = ConfigDict(extra="forbid")

    protocol: EmbeddingProtocol = "openai_compatible"
    baseUrl: str = ""
    apiKey: str | None = None
    model: str = ""
    dimensions: int | None = Field(default=None, ge=1, le=65536)
    concurrency: int = Field(default=8, ge=1, le=16)

    @field_validator("baseUrl")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        return value.strip()

    @field_validator("apiKey")
    @classmethod
    def _strip_api_key(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class VlmConfigInput(BaseModel):
    """Writable OpenAI-compatible VLM configuration."""

    model_config = ConfigDict(extra="forbid")

    baseUrl: str = ""
    apiKey: str | None = None
    model: str = ""
    concurrency: int = Field(default=2, ge=1, le=16)

    @field_validator("baseUrl")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        return value.strip()

    @field_validator("apiKey")
    @classmethod
    def _strip_api_key(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class RerankConfigInput(BaseModel):
    """Writable optional Rerank model configuration."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    protocol: RerankProtocol = "standard"
    baseUrl: str = ""
    apiKey: str | None = None
    model: str = ""
    concurrency: int = Field(default=2, ge=1, le=16)

    @field_validator("baseUrl")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        return value.strip()

    @field_validator("apiKey")
    @classmethod
    def _strip_api_key(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def _validate_when_enabled(self) -> RerankConfigInput:
        if self.enabled and (not self.baseUrl or not self.model):
            raise ValueError("启用 Rerank 时必须填写 baseUrl 和 model")
        return self


class ModelSettingsUpdateRequest(BaseModel):
    """Request body for PUT /api/v1/settings/models (supports step-by-step partial sections)."""

    model_config = ConfigDict(extra="forbid")

    embedding: EmbeddingConfigInput | None = None
    vlm: VlmConfigInput | None = None
    rerank: RerankConfigInput | None = None


class EmbeddingConfigResponse(BaseModel):
    """Masked Embedding model configuration returned to clients."""

    protocol: EmbeddingProtocol = "openai_compatible"
    baseUrl: str
    model: str
    dimensions: int | None
    concurrency: int = 8
    apiKeyMasked: str
    hasApiKey: bool
    isConfigured: bool


class VlmConfigResponse(BaseModel):
    """Masked VLM configuration returned to clients."""

    baseUrl: str
    model: str
    concurrency: int
    apiKeyMasked: str
    hasApiKey: bool
    isConfigured: bool


class RerankConfigResponse(BaseModel):
    """Masked Rerank model configuration returned to clients."""

    enabled: bool
    protocol: RerankProtocol = "standard"
    baseUrl: str
    model: str
    concurrency: int = 2
    apiKeyMasked: str
    hasApiKey: bool
    isConfigured: bool


class ModelSettingsResponse(BaseModel):
    """Response model for GET/PUT /api/v1/settings/models."""

    embedding: EmbeddingConfigResponse
    vlm: VlmConfigResponse
    rerank: RerankConfigResponse
    updatedAt: str | None = None


class ModelTestConfigOverride(BaseModel):
    """Optional unsaved model config passed to POST /api/v1/settings/models/test."""

    model_config = ConfigDict(extra="forbid")

    protocol: ModelProtocolOverride | None = None
    baseUrl: str | None = None
    apiKey: str | None = None
    model: str | None = None
    dimensions: int | None = Field(default=None, ge=1, le=65536)

    @field_validator("baseUrl")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("apiKey")
    @classmethod
    def _strip_api_key(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class ModelTestRequest(BaseModel):
    """Request body for POST /api/v1/settings/models/test."""

    model_config = ConfigDict(extra="forbid")

    target: ModelTestTarget
    config: ModelTestConfigOverride | None = None

    @model_validator(mode="after")
    def _validate_protocol_for_target(self) -> ModelTestRequest:
        if self.config is None or self.config.protocol is None:
            return self
        proto = self.config.protocol
        if self.target == "embedding" and proto not in ("openai_compatible", "vllm_multimodal"):
            raise ValueError(
                "Embedding 协议仅支持 openai_compatible 或 vllm_multimodal"
            )
        if self.target == "rerank" and proto not in ("standard", "vllm_multimodal"):
            raise ValueError("Rerank 协议仅支持 standard 或 vllm_multimodal")
        return self


class ModelTestResponse(BaseModel):
    """Diagnostic response for POST /api/v1/settings/models/test."""

    target: ModelTestTarget
    ok: bool
    latencyMs: int
    message: str
    model: str
    endpoint: str
    detectedDimensions: int | None = None
    upstreamStatus: int | None = None
    errorCode: str | None = None


class PreferencesUpdateRequest(BaseModel):
    """Request body for PUT /api/v1/settings/preferences."""

    model_config = ConfigDict(extra="forbid")

    theme: ThemeMode


class PreferencesResponse(BaseModel):
    """Response body for GET/PUT /api/v1/settings/preferences."""

    theme: ThemeMode = "light"
    updatedAt: str | None = None
