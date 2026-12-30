"""Integration tests for /api/v1/games CRUD, physical isolation, and cleanup."""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def _open_fds_under(target_dir: Path) -> list[str]:
    fd_dir = Path("/proc/self/fd")
    if not fd_dir.is_dir():
        return []
    prefix = str(target_dir.resolve())
    leaked: list[str] = []
    for entry in fd_dir.iterdir():
        try:
            resolved = os.readlink(entry)
        except OSError:
            continue
        if resolved.startswith(prefix):
            leaked.append(resolved)
    return leaked


def test_games_crud_creates_independent_directories_and_cleans_up_on_delete(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        # Initially empty list wrapper.
        empty_res = client.get("/api/v1/games")
        assert empty_res.status_code == 200
        assert empty_res.json() == {"items": [], "total": 0}

        # Create 2 independent game projects (one without slug, one with slug).
        res_a = client.post(
            "/api/v1/games",
            json={
                "name": "黑神话：悟空",
                "description": "西游暗黑奇幻动作冒险",
                "artStyleAnchor": "写实国风志怪，厚重宣纸水墨与冷峻石窟光影",
            },
        )
        assert res_a.status_code == 201
        game_a = res_a.json()
        assert game_a["slug"] is None
        assert game_a["name"] == "黑神话：悟空"
        assert game_a["stats"]["storageReady"] is True
        assert game_a["stats"]["indexStatus"] == "uninitialized"
        assert game_a["stats"]["entityCount"] == 0

        res_b = client.post(
            "/api/v1/games",
            json={
                "name": "Hollow Knight",
                "slug": "Hollow-Knight",
                "description": "圣巢昆虫王国世界观",
            },
        )
        assert res_b.status_code == 201
        game_b = res_b.json()
        assert game_b["slug"] == "hollow-knight"
        assert game_a["id"] != game_b["id"]

        # Verify completely independent physical directories and knowledge.db files.
        dir_a = settings.data_dir / "games" / game_a["id"]
        dir_b = settings.data_dir / "games" / game_b["id"]
        assert (settings.data_dir / "global.db").is_file()
        for game_dir in (dir_a, dir_b):
            assert (game_dir / "knowledge.db").is_file()
            assert (game_dir / "assets").is_dir()
            assert (game_dir / "thumbs").is_dir()
            assert (game_dir / "rawDocs").is_dir()

        # Verify list endpoint returns both games.
        list_res = client.get("/api/v1/games")
        assert list_res.status_code == 200
        list_body = list_res.json()
        assert list_body["total"] == 2
        assert {item["id"] for item in list_body["items"]} == {game_a["id"], game_b["id"]}

        # PATCH updates metadata and syncs meta.game_name inside knowledge.db.
        patch_res = client.patch(
            f"/api/v1/games/{game_a['id']}",
            json={
                "name": "黑神话：悟空（修订版）",
                "slug": "black-myth-wukong",
                "description": "西游后传世界观",
            },
        )
        assert patch_res.status_code == 200
        patched = patch_res.json()
        assert patched["name"] == "黑神话：悟空（修订版）"
        assert patched["slug"] == "black-myth-wukong"
        assert patched["description"] == "西游后传世界观"

        conn_a = sqlite3.connect(dir_a / "knowledge.db")
        try:
            meta_name = conn_a.execute(
                "SELECT value FROM meta WHERE key = 'game_name'"
            ).fetchone()[0]
            assert meta_name == "黑神话：悟空（修订版）"
        finally:
            conn_a.close()

        # Clearing slug with null succeeds without touching directory name.
        clear_slug_res = client.patch(
            f"/api/v1/games/{game_a['id']}",
            json={"slug": None},
        )
        assert clear_slug_res.status_code == 200
        assert clear_slug_res.json()["slug"] is None
        assert dir_a.is_dir()

        # DELETE removes game directory completely and leaves zero open FDs.
        del_res = client.delete(f"/api/v1/games/{game_a['id']}")
        assert del_res.status_code == 200
        assert del_res.json() == {"deleted": True, "id": game_a["id"]}
        assert not dir_a.exists()
        assert _open_fds_under(dir_a) == []
        assert dir_b.is_dir()

        # Subsequent GET returns 404.
        missing_res = client.get(f"/api/v1/games/{game_a['id']}")
        assert missing_res.status_code == 404
        assert missing_res.json()["error"]["code"] == "GAME_NOT_FOUND"


def test_game_index_status_tracks_global_embedding_dimension(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        # Configure global Embedding dimension = 1536 first.
        put_res = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "baseUrl": "https://api.openai.com/v1",
                    "apiKey": "sk-test-1234567890",
                    "model": "text-embedding-3-small",
                    "dimensions": 1536,
                }
            },
        )
        assert put_res.status_code == 200

        # New game automatically initializes vec0 tables at dimension 1536 -> ready.
        create_res = client.post("/api/v1/games", json={"name": "原神"})
        assert create_res.status_code == 201
        game = create_res.json()
        assert game["stats"]["indexStatus"] == "ready"
        assert game["stats"]["embeddingDim"] == 1536
        assert game["stats"]["embeddingModel"] == "text-embedding-3-small"
        assert game["stats"]["globalEmbeddingDim"] == 1536

        # Switch global Embedding dimension to 1024 -> game reports dim_mismatch.
        switch_res = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "baseUrl": "http://127.0.0.1:11434/v1",
                    "apiKey": "",
                    "model": "bge-m3",
                    "dimensions": 1024,
                }
            },
        )
        assert switch_res.status_code == 200

        refreshed = client.get(f"/api/v1/games/{game['id']}").json()
        assert refreshed["stats"]["indexStatus"] == "dim_mismatch"
        assert refreshed["stats"]["embeddingDim"] == 1536
        assert refreshed["stats"]["globalEmbeddingDim"] == 1024


def test_games_validation_conflicts_traversal_and_missing_disk_degradation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        # Create game with slug.
        first = client.post(
            "/api/v1/games",
            json={"name": "明日方舟", "slug": "arknights"},
        )
        assert first.status_code == 201
        first_id = first.json()["id"]

        # Duplicate slug fails with 409 and creates no extra directory on disk.
        dup = client.post(
            "/api/v1/games",
            json={"name": "明日方舟二创", "slug": "arknights"},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "GAME_SLUG_CONFLICT"
        assert len(list((settings.data_dir / "games").iterdir())) == 1

        # Invalid slug rejected with 422.
        bad_slug = client.post(
            "/api/v1/games",
            json={"name": "Bad Slug", "slug": "../escape"},
        )
        assert bad_slug.status_code == 422
        assert bad_slug.json()["error"]["code"] == "VALIDATION_ERROR"

        # Null non-nullable field in PATCH rejected with 422.
        null_name = client.patch(f"/api/v1/games/{first_id}", json={"name": None})
        assert null_name.status_code == 422

        # Invalid gameId / single-segment traversal attempts rejected with 400 INVALID_GAME_ID.
        for bad_id in ("not-a-uuid", "..%5Cglobal.db", "arknights"):
            res = client.get(f"/api/v1/games/{bad_id}")
            assert res.status_code == 400
            assert res.json()["error"]["code"] == "INVALID_GAME_ID"

        # Encoded slash traversal is blocked at routing level with unified 404.
        slash_res = client.get("/api/v1/games/..%2Fglobal.db")
        assert slash_res.status_code == 404
        assert slash_res.json()["error"]["code"] == "NOT_FOUND"

        # Valid but nonexistent UUID returns 404.
        unknown_id = str(uuid.uuid4())
        not_found = client.get(f"/api/v1/games/{unknown_id}")
        assert not_found.status_code == 404
        assert not_found.json()["error"]["code"] == "GAME_NOT_FOUND"

        # Simulate manual deletion of the game folder on disk: list degrades gracefully (no 500).
        shutil.rmtree(settings.data_dir / "games" / first_id)
        degraded_list = client.get("/api/v1/games")
        assert degraded_list.status_code == 200
        item = degraded_list.json()["items"][0]
        assert item["stats"]["storageReady"] is False
        assert item["stats"]["indexStatus"] == "missing"

        # DELETE can still clean up the stale registry row.
        cleanup = client.delete(f"/api/v1/games/{first_id}")
        assert cleanup.status_code == 200
        assert cleanup.json() == {"deleted": True, "id": first_id}
        assert client.get("/api/v1/games").json() == {"items": [], "total": 0}
