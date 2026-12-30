"""Health check and basic service metadata endpoints."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from app import __version__
from app.config import Settings
from app.mcp import MCP_ENDPOINT_PATH

router = APIRouter(prefix="/api/v1", tags=["system"])


class HealthResponse(BaseModel):
    """Response model for GET /api/v1/health."""

    model_config = ConfigDict(populate_by_name=True)

    status: str
    app: str
    version: str
    environment: str
    frontendDistReady: bool
    mcpReady: bool
    mcpPath: str
    timestamp: str


@router.get("/health", response_model=HealthResponse, summary="服务健康检查")
async def get_health(request: Request) -> HealthResponse:
    """Return service liveness, version, frontend bundle readiness, and MCP mount status."""
    settings: Settings = request.app.state.settings
    frontend_ready = (settings.frontend_dist_dir / "index.html").is_file()
    mcp_ready = getattr(request.app.state, "mcp_server", None) is not None
    mcp_path = str(getattr(request.app.state, "mcp_path", MCP_ENDPOINT_PATH))
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=__version__,
        environment=settings.env,
        frontendDistReady=frontend_ready,
        mcpReady=mcp_ready,
        mcpPath=mcp_path,
        timestamp=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    )
