"""Integration tests for per-game entities and entity_relations endpoints."""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db.sqlite_utils import utc_now_iso
from app.main import create_app


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def _create_game(client: TestClient, name: str, slug: str | None = None) -> dict:
    payload: dict = {"name": name}
    if slug is not None:
        payload["slug"] = slug
    res = client.post("/api/v1/games", json=payload)
    assert res.status_code == 201, res.text
    return res.json()


def test_entities_crud_filtering_aliases_extra_and_duplicate_names(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game = _create_game(client, "黑神话：悟空", "black-myth")
        game_id = game["id"]

        # Initially empty with all 5 typeCounts initialized to 0.
        empty_res = client.get(f"/api/v1/games/{game_id}/entities")
        assert empty_res.status_code == 200
        assert empty_res.json() == {
            "items": [],
            "total": 0,
            "totalAll": 0,
            "page": 1,
            "pageSize": 50,
            "typeCounts": {
                "character": 0,
                "scene": 0,
                "prop": 0,
                "faction": 0,
                "concept": 0,
            },
            "factions": [],
            "factionSuggestions": [],
            "folderCounts": {},
            "folders": [],
        }

        # Create a faction, two characters (duplicate name allowed), scene, prop, and concept.
        faction_res = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={
                "type": "faction",
                "name": "花果山",
                "summary": "东胜神洲妖猴聚居圣地与阵营",
                "visualAnchor": "仙雾缭绕的山林瀑布与水帘洞石刻",
            },
        )
        assert faction_res.status_code == 201
        faction_entity = faction_res.json()

        char_res = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={
                "type": "character",
                "name": "天命人",
                "aliases": ["小猴子", "齐天大圣传人", "小猴子", "  "],
                "faction": "花果山",
                "summary": "踏上西游故土寻回六根的年轻猴妖。",
                "personalitySpeech": "寡言坚毅，鲜少开口，重情守诺。",
                "visualAnchor": "金箍虎皮裙，锁子黄金甲，手持如意金箍棒，眉目冷峻。",
                "extra": {"武器": "如意金箍棒", "首次登场": "序章"},
            },
        )
        assert char_res.status_code == 201
        char = char_res.json()
        assert char["aliases"] == ["小猴子", "齐天大圣传人"]
        assert char["extra"] == {"武器": "如意金箍棒", "首次登场": "序章"}
        assert char["relations"] == []
        assert char["assets"] == []
        assert char["assetCount"] == 0
        assert char["relationCount"] == 0

        # Duplicate name within same game & same type is allowed (UUID-addressed).
        dup_char_res = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={
                "type": "character",
                "name": "天命人",
                "faction": "灵山",
                "summary": "大圣残躯形态对照记录",
            },
        )
        assert dup_char_res.status_code == 201
        dup_char = dup_char_res.json()
        assert dup_char["id"] != char["id"]

        scene_res = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={
                "type": "scene",
                "name": "黑风山",
                "faction": "黑风洞",
                "summary": "第一回主舞台，古刹焦土与密林山道。",
                "visualAnchor": "枯松古碑、烟雾缭绕的观音禅院残垣。",
            },
        )
        assert scene_res.status_code == 201

        prop_res = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={
                "type": "prop",
                "name": "紧箍",
                "faction": "灵山",
                "visualAnchor": "暗金细纹金属环，表面镌刻梵文。",
            },
        )
        assert prop_res.status_code == 201

        concept_res = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={
                "type": "concept",
                "name": "六根",
                "aliases": ["眼耳鼻舌身意"],
                "summary": "大圣陨落后散落各地的六件根器。",
            },
        )
        assert concept_res.status_code == 201

        # Verify game stats reflect entityCount == 6.
        game_after = client.get(f"/api/v1/games/{game_id}").json()
        assert game_after["stats"]["entityCount"] == 6

        # Filter by type preserves full game-wide typeCounts & factions.
        chars_only = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"type": "character"},
        )
        assert chars_only.status_code == 200
        body = chars_only.json()
        assert body["total"] == 2
        assert body["typeCounts"] == {
            "character": 2,
            "scene": 1,
            "prop": 1,
            "faction": 1,
            "concept": 1,
        }
        assert set(body["factions"]) == {"花果山", "灵山", "黑风洞"}
        assert "花果山" in body["factionSuggestions"]

        # Filter by faction.
        lingshan_only = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"faction": "灵山"},
        )
        assert lingshan_only.status_code == 200
        assert {item["name"] for item in lingshan_only.json()["items"]} == {"天命人", "紧箍"}

        # Search q matches aliases, visual_anchor, personality_speech, etc.
        by_alias = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"q": "齐天大圣"},
        )
        assert by_alias.status_code == 200
        assert [item["id"] for item in by_alias.json()["items"]] == [char["id"]]

        by_visual = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"q": "梵文"},
        )
        assert by_visual.status_code == 200
        assert [item["name"] for item in by_visual.json()["items"]] == ["紧箍"]

        # Partial PATCH updates only specified fields and preserves untouched fields.
        patch_res = client.patch(
            f"/api/v1/games/{game_id}/entities/{char['id']}",
            json={
                "aliases": ["小猴子", "无名行者"],
                "extra": {"武器": "金箍棒", "章回": "全六回"},
            },
        )
        assert patch_res.status_code == 200
        patched = patch_res.json()
        assert patched["name"] == "天命人"
        assert patched["faction"] == "花果山"
        assert patched["aliases"] == ["小猴子", "无名行者"]
        assert patched["extra"] == {"武器": "金箍棒", "章回": "全六回"}

        # Reject null on non-nullable field in PATCH.
        bad_patch = client.patch(
            f"/api/v1/games/{game_id}/entities/{char['id']}",
            json={"name": None},
        )
        assert bad_patch.status_code == 422

        # Delete entity removes it cleanly.
        del_res = client.delete(f"/api/v1/games/{game_id}/entities/{faction_entity['id']}")
        assert del_res.status_code == 200
        assert del_res.json() == {"deleted": True, "id": faction_entity["id"]}

        missing = client.get(f"/api/v1/games/{game_id}/entities/{faction_entity['id']}")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "ENTITY_NOT_FOUND"


def test_entity_relations_direction_stages_dedupe_and_cascade(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game_id = _create_game(client, "星穹铁道")["id"]

        danheng = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "丹恒", "faction": "星穹列车"},
        ).json()
        blade = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "刃", "faction": "星核猎手"},
        ).json()
        luofu = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "scene", "name": "仙舟罗浮"},
        ).json()

        # Self-relation is forbidden.
        self_rel = client.post(
            f"/api/v1/games/{game_id}/relations",
            json={
                "sourceEntityId": danheng["id"],
                "targetEntityId": danheng["id"],
                "relationType": "宿敌",
            },
        )
        assert self_rel.status_code == 400
        assert self_rel.json()["error"]["code"] == "SELF_RELATION_NOT_ALLOWED"

        # Create relation in stage 1.
        rel1_res = client.post(
            f"/api/v1/games/{game_id}/relations",
            json={
                "sourceEntityId": blade["id"],
                "targetEntityId": danheng["id"],
                "relationType": "追杀",
                "stage": "仙舟罗浮篇",
                "description": "因云上五骁旧怨追踪饮月转世。",
            },
        )
        assert rel1_res.status_code == 201
        rel1 = rel1_res.json()
        assert rel1["sourceEntity"]["name"] == "刃"
        assert rel1["targetEntity"]["name"] == "丹恒"

        # Exact duplicate (same direction, relationType, stage) rejected with 409.
        dup_rel = client.post(
            f"/api/v1/games/{game_id}/relations",
            json={
                "sourceEntityId": blade["id"],
                "targetEntityId": danheng["id"],
                "relationType": "追杀",
                "stage": "仙舟罗浮篇",
            },
        )
        assert dup_rel.status_code == 409
        assert dup_rel.json()["error"]["code"] == "RELATION_ALREADY_EXISTS"

        # Same pair with a different stage/relationType is allowed!
        rel2_res = client.post(
            f"/api/v1/games/{game_id}/relations",
            json={
                "sourceEntityId": blade["id"],
                "targetEntityId": danheng["id"],
                "relationType": "昔日同袍",
                "stage": "云上五骁时期",
                "description": "应星与丹枫曾并肩作战。",
            },
        )
        assert rel2_res.status_code == 201
        rel2 = rel2_res.json()

        # Outgoing relation from danheng to scene.
        rel3_res = client.post(
            f"/api/v1/games/{game_id}/relations",
            json={
                "sourceEntityId": danheng["id"],
                "targetEntityId": luofu["id"],
                "relationType": "故地重游",
            },
        )
        assert rel3_res.status_code == 201
        rel3 = rel3_res.json()

        # GET danheng returns 1 outgoing + 2 incoming relations with perspective fields.
        detail_danheng = client.get(f"/api/v1/games/{game_id}/entities/{danheng['id']}").json()
        assert detail_danheng["relationCount"] == 3
        directions = {
            r["id"]: (r["direction"], r["otherEntity"]["name"])
            for r in detail_danheng["relations"]
        }
        assert directions[rel1["id"]] == ("incoming", "刃")
        assert directions[rel2["id"]] == ("incoming", "刃")
        assert directions[rel3["id"]] == ("outgoing", "仙舟罗浮")

        # Delete one relation explicitly.
        del_rel = client.delete(f"/api/v1/games/{game_id}/relations/{rel2['id']}")
        assert del_rel.status_code == 200
        assert del_rel.json() == {"deleted": True, "id": rel2["id"]}

        # Deleting a non-existent relation returns 404.
        del_missing = client.delete(f"/api/v1/games/{game_id}/relations/{rel2['id']}")
        assert del_missing.status_code == 404
        assert del_missing.json()["error"]["code"] == "RELATION_NOT_FOUND"

        # Deleting entity blade cascades rel1 so danheng only has rel3 left.
        del_blade = client.delete(f"/api/v1/games/{game_id}/entities/{blade['id']}")
        assert del_blade.status_code == 200

        after_cascade = client.get(f"/api/v1/games/{game_id}/entities/{danheng['id']}").json()
        assert after_cascade["relationCount"] == 1
        assert [r["id"] for r in after_cascade["relations"]] == [rel3["id"]]


def test_entities_and_relations_strict_physical_isolation_between_games(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game_a = _create_game(client, "Game A")["id"]
        game_b = _create_game(client, "Game B")["id"]

        ent_a1 = client.post(
            f"/api/v1/games/{game_a}/entities",
            json={"type": "character", "name": "梅琳娜"},
        ).json()
        ent_a2 = client.post(
            f"/api/v1/games/{game_a}/entities",
            json={"type": "scene", "name": "宁姆格福"},
        ).json()
        rel_a = client.post(
            f"/api/v1/games/{game_a}/relations",
            json={
                "sourceEntityId": ent_a1["id"],
                "targetEntityId": ent_a2["id"],
                "relationType": "初次同行于",
            },
        ).json()

        ent_b1 = client.post(
            f"/api/v1/games/{game_b}/entities",
            json={"type": "character", "name": "小骑士"},
        ).json()

        # Game B list only sees Game B entities.
        list_b = client.get(f"/api/v1/games/{game_b}/entities").json()
        assert [item["id"] for item in list_b["items"]] == [ent_b1["id"]]

        # Accessing Game A entity via Game B URL returns 404.
        cross_get = client.get(f"/api/v1/games/{game_b}/entities/{ent_a1['id']}")
        assert cross_get.status_code == 404
        assert cross_get.json()["error"]["code"] == "ENTITY_NOT_FOUND"

        cross_patch = client.patch(
            f"/api/v1/games/{game_b}/entities/{ent_a1['id']}",
            json={"name": "串台修改"},
        )
        assert cross_patch.status_code == 404

        cross_delete = client.delete(f"/api/v1/games/{game_b}/entities/{ent_a1['id']}")
        assert cross_delete.status_code == 404

        # Cross-game relation creation fails with 404 ENTITY_NOT_FOUND.
        cross_rel = client.post(
            f"/api/v1/games/{game_b}/relations",
            json={
                "sourceEntityId": ent_b1["id"],
                "targetEntityId": ent_a1["id"],
                "relationType": "跨游戏联动",
            },
        )
        assert cross_rel.status_code == 404
        assert cross_rel.json()["error"]["code"] == "ENTITY_NOT_FOUND"

        # Deleting Game A relation via Game B fails with 404.
        cross_del_rel = client.delete(f"/api/v1/games/{game_b}/relations/{rel_a['id']}")
        assert cross_del_rel.status_code == 404
        assert cross_del_rel.json()["error"]["code"] == "RELATION_NOT_FOUND"

        # Invalid IDs and nonexistent game return explicit error codes.
        assert client.get("/api/v1/games/not-uuid/entities").status_code == 400
        assert (
            client.get(f"/api/v1/games/{uuid.uuid4()}/entities").json()["error"]["code"]
            == "GAME_NOT_FOUND"
        )
        bad_ent = client.get(f"/api/v1/games/{game_a}/entities/bad-id")
        assert bad_ent.status_code == 400
        assert bad_ent.json()["error"]["code"] == "INVALID_ENTITY_ID"
        bad_rel = client.delete(f"/api/v1/games/{game_a}/relations/bad-id")
        assert bad_rel.status_code == 400
        assert bad_rel.json()["error"]["code"] == "INVALID_RELATION_ID"


def test_entity_cover_fallback_and_bound_assets_contract(tmp_path: Path) -> None:
    """Verify coverThumbUrl, assetCount, coverAssetId validation, and bound assets list."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game_id = _create_game(client, "明日方舟")["id"]
        amiya = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "阿米娅", "faction": "罗德岛"},
        ).json()

        # Setting nonexistent coverAssetId fails cleanly with 404 ASSET_NOT_FOUND.
        missing_cover = client.patch(
            f"/api/v1/games/{game_id}/entities/{amiya['id']}",
            json={"coverAssetId": str(uuid.uuid4())},
        )
        assert missing_cover.status_code == 404
        assert missing_cover.json()["error"]["code"] == "ASSET_NOT_FOUND"

        # Seed two assets & asset_entities directly in this game's knowledge.db.
        asset_cg_id = str(uuid.uuid4())
        asset_portrait_id = str(uuid.uuid4())
        now = utc_now_iso()
        db_path = settings.data_dir / "games" / game_id / "knowledge.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(
                """
                INSERT INTO assets (
                    id, original_name, storage_name, thumb_name, mime_type,
                    file_size, width, height, sha256, tags_json, vlm_caption,
                    vlm_status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset_cg_id,
                    "cg.png",
                    f"{asset_cg_id}.png",
                    f"{asset_cg_id}.webp",
                    "image/png",
                    1024,
                    1920,
                    1080,
                    "sha-cg-1",
                    '["剧情CG"]',
                    "舰桥远景",
                    "done",
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO assets (
                    id, original_name, storage_name, thumb_name, mime_type,
                    file_size, width, height, sha256, tags_json, vlm_caption,
                    vlm_status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset_portrait_id,
                    "portrait.png",
                    f"{asset_portrait_id}.png",
                    f"{asset_portrait_id}.webp",
                    "image/png",
                    2048,
                    800,
                    1200,
                    "sha-portrait-1",
                    '["立绘"]',
                    "蓝黑大衣兔耳少女正面立绘",
                    "done",
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO asset_entities (
                    asset_id, entity_id, asset_role, note, sort_order, created_at
                )
                VALUES (?, ?, 'cg_screenshot', '主线CG', 0, ?)
                """,
                (asset_cg_id, amiya["id"], now),
            )
            conn.execute(
                """
                INSERT INTO asset_entities (
                    asset_id, entity_id, asset_role, note, sort_order, created_at
                )
                VALUES (?, ?, 'default_portrait', '默认立绘', 1, ?)
                """,
                (asset_portrait_id, amiya["id"], now),
            )
            conn.commit()
        finally:
            conn.close()

        # Without explicit coverAssetId, effective cover prefers default_portrait.
        listed = client.get(f"/api/v1/games/{game_id}/entities").json()["items"][0]
        assert listed["assetCount"] == 2
        assert listed["coverAssetId"] is None
        assert listed["effectiveCoverAssetId"] == asset_portrait_id
        expected_portrait_thumb = (
            f"/api/v1/games/{game_id}/assets/{asset_portrait_id}/thumb"
        )
        assert listed["coverThumbUrl"] == expected_portrait_thumb

        # Explicit coverAssetId overrides fallback; GET detail returns both assets.
        patched = client.patch(
            f"/api/v1/games/{game_id}/entities/{amiya['id']}",
            json={"coverAssetId": asset_cg_id},
        ).json()
        assert patched["coverAssetId"] == asset_cg_id
        assert patched["effectiveCoverAssetId"] == asset_cg_id
        assert patched["coverThumbUrl"] == f"/api/v1/games/{game_id}/assets/{asset_cg_id}/thumb"
        assert len(patched["assets"]) == 2
        assert patched["assets"][0]["assetRole"] == "default_portrait"
        assert patched["assets"][1]["assetRole"] == "cg_screenshot"

        # Clearing coverAssetId with null reverts to default_portrait fallback.
        cleared = client.patch(
            f"/api/v1/games/{game_id}/entities/{amiya['id']}",
            json={"coverAssetId": None},
        ).json()
        assert cleared["coverAssetId"] is None
        assert cleared["effectiveCoverAssetId"] == asset_portrait_id


def test_entities_list_sorting_modes(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game_id = _create_game(client, "排序测试游戏")["id"]

        char_c = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "Charlie"},
        ).json()
        char_a = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "Alice"},
        ).json()
        char_b = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "Bob"},
        ).json()

        # Bind 2 assets to Alice, 1 asset to Charlie, 0 to Bob.
        db_path = settings.data_dir / "games" / game_id / "knowledge.db"
        now = utc_now_iso()
        conn = sqlite3.connect(db_path)
        try:
            for idx, target_id in enumerate([char_a["id"], char_a["id"], char_c["id"]]):
                aid = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO assets (
                        id, original_name, storage_name, thumb_name, mime_type,
                        file_size, width, height, sha256, tags_json, vlm_caption,
                        vlm_status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, 'image/png', 100, 100, 100, ?, '[]', '', 'none', ?, ?)
                    """,
                    (aid, f"img_{idx}.png", f"{aid}.png", f"{aid}.webp", f"sha-{idx}", now, now),
                )
                conn.execute(
                    """
                    INSERT INTO asset_entities (
                        asset_id, entity_id, asset_role, note, sort_order, created_at
                    )
                    VALUES (?, ?, 'default_portrait', '', 0, ?)
                    """,
                    (aid, target_id, now),
                )
            conn.commit()
        finally:
            conn.close()

        by_name = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"type": "character", "sort": "name_asc"},
        )
        assert by_name.status_code == 200
        assert [item["name"] for item in by_name.json()["items"]] == [
            "Alice",
            "Bob",
            "Charlie",
        ]

        by_assets = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"type": "character", "sort": "assets_desc"},
        )
        assert by_assets.status_code == 200
        assert [item["name"] for item in by_assets.json()["items"]] == [
            "Alice",
            "Charlie",
            "Bob",
        ]

        # Touch Bob so updated_desc puts Bob first.
        client.patch(
            f"/api/v1/games/{game_id}/entities/{char_b['id']}",
            json={"summary": "latest"},
        )
        by_updated = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"type": "character", "sort": "updated_desc"},
        )
        assert by_updated.status_code == 200
        assert by_updated.json()["items"][0]["name"] == "Bob"
