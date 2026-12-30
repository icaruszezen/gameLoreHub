"""Tests for health endpoint, request ID propagation, and unified error envelopes."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.testclient import TestClient

from app import __version__
from app.config import Settings
from app.errors import BadRequestError
from app.main import create_app


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def test_health_endpoint_returns_expected_payload(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        response = client.get("/api/v1/health", headers={"X-Request-ID": "req-health-1"})

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "req-health-1"
    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == "GameLoreHub"
    assert body["version"] == __version__
    assert body["environment"] == "test"
    assert body["frontendDistReady"] is False
    assert body["mcpReady"] is True
    assert body["mcpPath"] == "/mcp"
    assert body["timestamp"].endswith("Z")


def test_unknown_api_route_returns_unified_404_envelope(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        response = client.get("/api/v1/non-existent")
        post_missing = client.post("/api/v1/non-existent")
        wrong_method = client.post("/api/v1/health")

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["details"] is None
    assert body["requestId"] == response.headers["x-request-id"]

    assert post_missing.status_code == 404
    assert post_missing.json()["error"]["code"] == "NOT_FOUND"

    assert wrong_method.status_code == 405
    assert wrong_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_app_error_validation_error_and_unhandled_error(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    test_router = APIRouter(prefix="/api/v1/_test")

    @test_router.get("/domain-error")
    async def trigger_domain_error() -> None:
        raise BadRequestError(
            "向量维度不匹配，请重建索引",
            code="EMBEDDING_DIM_MISMATCH",
            details={"expected": 1536, "actual": 1024},
        )

    @test_router.get("/validate")
    async def trigger_validation(limit: int = Query(..., ge=1)) -> dict[str, int]:
        return {"limit": limit}

    @test_router.get("/boom")
    async def trigger_unexpected() -> None:
        raise RuntimeError("sensitive internal secret")

    # Insert test routes ahead of the SPA catch-all route.
    app.include_router(test_router)
    test_routes = app.router.routes[-3:]
    del app.router.routes[-3:]
    app.router.routes[0:0] = test_routes

    with TestClient(app, raise_server_exceptions=False) as client:
        res_domain = client.get("/api/v1/_test/domain-error")
        assert res_domain.status_code == 400
        assert res_domain.json()["error"] == {
            "code": "EMBEDDING_DIM_MISMATCH",
            "message": "向量维度不匹配，请重建索引",
            "details": {"expected": 1536, "actual": 1024},
        }

        res_val = client.get("/api/v1/_test/validate", params={"limit": "0"})
        assert res_val.status_code == 422
        val_body = res_val.json()
        assert val_body["error"]["code"] == "VALIDATION_ERROR"
        assert isinstance(val_body["error"]["details"], list)
        assert len(val_body["error"]["details"]) == 1

        res_boom = client.get("/api/v1/_test/boom")
        assert res_boom.status_code == 500
        boom_body = res_boom.json()
        assert boom_body["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert "sensitive internal secret" not in boom_body["error"]["message"]
        assert boom_body["error"]["details"] is None
