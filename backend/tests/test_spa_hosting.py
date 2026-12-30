"""Tests for single-process static asset serving and SPA history fallback."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_app_with_dist(tmp_path: Path, create_dist: bool) -> TestClient:
    dist_dir = tmp_path / "dist"
    if create_dist:
        assets_dir = dist_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        (dist_dir / "index.html").write_text(
            "<!doctype html><html><body><div id='root'>GameLoreHub SPA</div></body></html>",
            encoding="utf-8",
        )
        (assets_dir / "main.js").write_text("console.log('ok');", encoding="utf-8")

    settings = Settings(
        env="production",
        data_dir=tmp_path / "data",
        frontend_dist_dir=dist_dir,
        cors_origins=[],
    )
    return TestClient(create_app(settings))


def test_returns_clear_503_when_frontend_dist_missing(tmp_path: Path) -> None:
    with _make_app_with_dist(tmp_path, create_dist=False) as client:
        res = client.get("/")

    assert res.status_code == 503
    body = res.json()
    assert body["error"]["code"] == "FRONTEND_NOT_BUILT"
    assert "frontend/dist/index.html" in body["error"]["message"]


def test_serves_static_assets_and_spa_fallback(tmp_path: Path) -> None:
    with _make_app_with_dist(tmp_path, create_dist=True) as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["frontendDistReady"] is True

        root = client.get("/")
        assert root.status_code == 200
        assert "GameLoreHub SPA" in root.text

        deep_route = client.get("/games/elden-ring/entities")
        assert deep_route.status_code == 200
        assert "GameLoreHub SPA" in deep_route.text

        asset = client.get("/assets/main.js")
        assert asset.status_code == 200
        assert "console.log('ok')" in asset.text
        assert "immutable" in asset.headers.get("cache-control", "")

        missing_asset = client.get("/assets/missing.js")
        assert missing_asset.status_code == 404
        assert missing_asset.json()["error"]["code"] == "ASSET_NOT_FOUND"

        unknown_api = client.get("/api/v1/unknown")
        assert unknown_api.status_code == 404
        assert unknown_api.json()["error"]["code"] == "NOT_FOUND"

        unknown_mcp = client.get("/mcp/unknown")
        assert unknown_mcp.status_code == 404
        assert unknown_mcp.json()["error"]["code"] == "NOT_FOUND"
