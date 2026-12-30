"""Global model configuration, connectivity test, and UI preferences endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas.settings import (
    ModelSettingsResponse,
    ModelSettingsUpdateRequest,
    ModelTestRequest,
    ModelTestResponse,
    PreferencesResponse,
    PreferencesUpdateRequest,
)
from app.services.model_probe import ModelProbeService
from app.services.settings_service import SettingsService

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])


def _get_settings_service(request: Request) -> SettingsService:
    return request.app.state.settings_service


def _get_probe_service(request: Request) -> ModelProbeService:
    return request.app.state.model_probe_service


@router.get(
    "/models",
    response_model=ModelSettingsResponse,
    summary="获取全局模型配置（API Key 已脱敏）",
)
async def get_models_settings(request: Request) -> ModelSettingsResponse:
    """Return masked Embedding, VLM, and Rerank model configurations."""
    return await _get_settings_service(request).get_models_settings()


@router.put(
    "/models",
    response_model=ModelSettingsResponse,
    summary="更新全局模型配置",
)
async def update_models_settings(
    payload: ModelSettingsUpdateRequest,
    request: Request,
) -> ModelSettingsResponse:
    """Update Embedding, VLM, and/or Rerank model configurations."""
    return await _get_settings_service(request).update_models_settings(payload)


@router.post(
    "/models/test",
    response_model=ModelTestResponse,
    summary="测试指定模型连通性与 Embedding 维度探测",
)
async def test_model_connectivity(
    payload: ModelTestRequest,
    request: Request,
) -> ModelTestResponse:
    """Run a side-effect-free connectivity and dimension probe for the target model."""
    return await _get_probe_service(request).test_model(payload)


@router.get(
    "/preferences",
    response_model=PreferencesResponse,
    summary="获取全局界面偏好",
)
async def get_preferences(request: Request) -> PreferencesResponse:
    """Return global UI preferences such as default theme mode."""
    return await _get_settings_service(request).get_preferences()


@router.put(
    "/preferences",
    response_model=PreferencesResponse,
    summary="更新全局界面偏好",
)
async def update_preferences(
    payload: PreferencesUpdateRequest,
    request: Request,
) -> PreferencesResponse:
    """Update global UI preferences."""
    return await _get_settings_service(request).update_preferences(payload)
