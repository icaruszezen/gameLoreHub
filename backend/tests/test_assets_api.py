"""Integration tests for per-game visual assets (DAM) endpoints, dedupe, thumbs, and isolation."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app


def _make_settings(tmp_path: Path, *, max_asset_size_mb: int = 50) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        max_asset_size_mb=max_asset_size_mb,
        cors_origins=["http://localhost:5173"],
    )


def _create_game(client: TestClient, name: str, slug: str | None = None) -> dict:
    payload: dict = {"name": name}
    if slug is not None:
        payload["slug"] = slug
    res = client.post("/api/v1/games", json=payload)
    assert res.status_code == 201, res.text
    return res.json()


def _create_entity(
    client: TestClient,
    game_id: str,
    *,
    entity_type: str,
    name: str,
) -> dict:
    res = client.post(
        f"/api/v1/games/{game_id}/entities",
        json={"type": entity_type, "name": name},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _make_image_bytes(
    *,
    fmt: str = "PNG",
    size: tuple[int, int] = (800, 400),
    color: tuple[int, ...] = (40, 90, 110, 255),
    mode: str = "RGBA",
    exif_orientation: int | None = None,
) -> bytes:
    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    save_kwargs: dict = {"format": fmt}
    if exif_orientation is not None:
        exif = img.getexif()
        exif[0x0112] = exif_orientation
        save_kwargs["exif"] = exif.tobytes()
    img.save(buf, **save_kwargs)
    return buf.getvalue()


def _make_animated_gif_bytes(size: tuple[int, int] = (600, 300)) -> bytes:
    frame1 = Image.new("RGB", size, (30, 60, 90))
    frame2 = Image.new("RGB", size, (90, 60, 30))
    buf = io.BytesIO()
    frame1.save(buf, format="GIF", save_all=True, append_images=[frame2], duration=100, loop=0)
    return buf.getvalue()


def test_upload_formats_thumbnails_exif_streaming_and_fault_tolerance(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, max_asset_size_mb=1)
    app = create_app(settings)

    with TestClient(app) as client:
        game = _create_game(client, "黑神话：悟空", "black-myth")
        game_id = game["id"]

        png_bytes = _make_image_bytes(fmt="PNG", size=(1200, 600), color=(20, 80, 100, 180))
        # JPEG stored as 600x400 with EXIF orientation 6 (90° CW) -> displayed 400x600.
        jpg_bytes = _make_image_bytes(
            fmt="JPEG",
            size=(600, 400),
            color=(120, 80, 50),
            mode="RGB",
            exif_orientation=6,
        )
        webp_bytes = _make_image_bytes(fmt="WEBP", size=(300, 200), color=(10, 40, 60), mode="RGB")
        gif_bytes = _make_animated_gif_bytes((640, 320))
        bmp_bytes = _make_image_bytes(fmt="BMP", size=(500, 500), color=(80, 80, 80), mode="RGB")
        tiff_bytes = _make_image_bytes(fmt="TIFF", size=(700, 350), color=(50, 90, 40), mode="RGB")
        oversized_bytes = b"\x89PNG" + b"\x00" * (1024 * 1024 + 128)

        res = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[
                ("files", ("天命人立绘.png", png_bytes, "image/png")),
                ("files", ("rotated.jpg", jpg_bytes, "image/jpeg")),
                ("files", ("small.webp", webp_bytes, "image/webp")),
                ("files", ("anim.gif", gif_bytes, "image/gif")),
                ("files", ("map.bmp", bmp_bytes, "image/bmp")),
                ("files", ("scan.tiff", tiff_bytes, "image/tiff")),
                ("files", ("corrupt.png", b"definitely not an image", "image/png")),
                ("files", ("empty.png", b"", "image/png")),
                ("files", ("huge.png", oversized_bytes, "image/png")),
            ],
            data={
                "tags": json.dumps(["官方立绘", "高清", "高清"], ensure_ascii=False),
                "autoVlm": "true",
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["totalCount"] == 9
        assert body["createdCount"] == 6
        assert body["duplicateCount"] == 0
        assert body["failedCount"] == 3

        items_by_name = {item["filename"]: item for item in body["items"]}
        assert items_by_name["corrupt.png"]["status"] == "failed"
        assert items_by_name["corrupt.png"]["errorCode"] == "INVALID_IMAGE"
        assert items_by_name["empty.png"]["status"] == "failed"
        assert items_by_name["empty.png"]["errorCode"] == "EMPTY_FILE"
        assert items_by_name["huge.png"]["status"] == "failed"
        assert items_by_name["huge.png"]["errorCode"] == "FILE_TOO_LARGE"

        # Verify PNG lossless storage, SHA-256, alpha-preserving 400px WebP thumbnail, and ETag.
        png_asset = items_by_name["天命人立绘.png"]["asset"]
        assert png_asset["width"] == 1200
        assert png_asset["height"] == 600
        assert png_asset["mimeType"] == "image/png"
        assert png_asset["sha256"] == hashlib.sha256(png_bytes).hexdigest()
        assert png_asset["tags"] == ["官方立绘", "高清"]
        assert png_asset["vlmStatus"] == "none"

        file_res = client.get(png_asset["fileUrl"])
        assert file_res.status_code == 200
        assert file_res.content == png_bytes
        assert file_res.headers["content-type"] == "image/png"
        assert "etag" in file_res.headers

        # Conditional GET with ETag returns 304.
        not_mod = client.get(
            png_asset["fileUrl"],
            headers={"If-None-Match": file_res.headers["etag"]},
        )
        assert not_mod.status_code == 304

        thumb_res = client.get(png_asset["thumbUrl"])
        assert thumb_res.status_code == 200
        assert thumb_res.headers["content-type"] == "image/webp"
        with Image.open(io.BytesIO(thumb_res.content)) as thumb_img:
            assert thumb_img.format == "WEBP"
            assert thumb_img.size == (400, 200)
            assert thumb_img.mode == "RGBA"

        # Verify EXIF orientation was respected on JPEG metadata and thumbnail.
        jpg_asset = items_by_name["rotated.jpg"]["asset"]
        assert jpg_asset["width"] == 400
        assert jpg_asset["height"] == 600
        jpg_thumb_res = client.get(jpg_asset["thumbUrl"])
        assert jpg_thumb_res.status_code == 200
        with Image.open(io.BytesIO(jpg_thumb_res.content)) as jpg_thumb:
            assert jpg_thumb.size == (267, 400) or (
                jpg_thumb.height == 400 and jpg_thumb.width <= 400
            )

        # Verify smaller WebP image is not upscaled beyond its native 300x200 size.
        small_asset = items_by_name["small.webp"]["asset"]
        small_thumb_res = client.get(small_asset["thumbUrl"])
        with Image.open(io.BytesIO(small_thumb_res.content)) as small_thumb:
            assert small_thumb.size == (300, 200)

        # Verify on-disk layout matches assets/<uuid>.<ext> and thumbs/<uuid>.webp.
        game_dir = settings.data_dir / "games" / game_id
        assert len(list((game_dir / "assets").iterdir())) == 6
        assert len(list((game_dir / "thumbs").iterdir())) == 6


def test_sha256_dedupe_auto_binding_and_cross_game_isolation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game_a = _create_game(client, "游戏 A", "game-a")
        game_b = _create_game(client, "游戏 B", "game-b")
        char_a1 = _create_entity(client, game_a["id"], entity_type="character", name="角色甲")
        char_a2 = _create_entity(client, game_a["id"], entity_type="character", name="角色乙")

        cg_bytes = _make_image_bytes(fmt="PNG", size=(900, 500), color=(60, 75, 95, 255))

        # 1. First upload without entity binding, with initial tags.
        first = client.post(
            f"/api/v1/games/{game_a['id']}/assets/upload",
            files=[("files", ("group_cg.png", cg_bytes, "image/png"))],
            data={"tags": "群像CG, 第一章"},
        )
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["createdCount"] == 1
        asset_id = first_body["items"][0]["asset"]["id"]
        assert first_body["items"][0]["asset"]["tags"] == ["群像CG", "第一章"]

        # 2. Duplicate upload without entity binding -> reused, no extra files on disk.
        dup_plain = client.post(
            f"/api/v1/games/{game_a['id']}/assets/upload",
            files=[("files", ("renamed_copy.png", cg_bytes, "image/png"))],
            data={"tags": "新标签不应覆盖"},
        )
        assert dup_plain.status_code == 200
        dup_item = dup_plain.json()["items"][0]
        assert dup_item["status"] == "duplicate"
        assert dup_item["duplicate"] is True
        assert dup_item["bindingAdded"] is False
        assert dup_item["asset"]["id"] == asset_id
        # Existing tags preserved untouched.
        assert dup_item["asset"]["tags"] == ["群像CG", "第一章"]

        # 3. Duplicate upload carrying entityId (char_a1) + assetRole reuses asset & adds binding.
        dup_bind1 = client.post(
            f"/api/v1/games/{game_a['id']}/assets/upload",
            files=[("files", ("cg_in_char1.png", cg_bytes, "image/png"))],
            data={
                "entityId": char_a1["id"],
                "assetRole": "cg_screenshot",
                "note": "片头决战同框",
            },
        )
        assert dup_bind1.status_code == 200
        bind1_item = dup_bind1.json()["items"][0]
        assert bind1_item["status"] == "duplicate"
        assert bind1_item["duplicate"] is True
        assert bind1_item["bindingAdded"] is True
        assert bind1_item["asset"]["id"] == asset_id
        assert len(bind1_item["asset"]["entities"]) == 1
        assert bind1_item["asset"]["entities"][0]["entityId"] == char_a1["id"]
        assert bind1_item["asset"]["entities"][0]["assetRole"] == "cg_screenshot"

        # 4. Duplicate upload with SAME (char_a1, cg_screenshot) -> bindingAdded is False.
        dup_bind_same = client.post(
            f"/api/v1/games/{game_a['id']}/assets/upload",
            files=[("files", ("cg_in_char1_again.png", cg_bytes, "image/png"))],
            data={"entityId": char_a1["id"], "assetRole": "cg_screenshot"},
        )
        assert dup_bind_same.json()["items"][0]["bindingAdded"] is False

        # 5. Duplicate upload with char_a2 -> adds second binding on the SAME asset!
        dup_bind2 = client.post(
            f"/api/v1/games/{game_a['id']}/assets/upload",
            files=[("files", ("cg_in_char2.png", cg_bytes, "image/png"))],
            data={"entityId": char_a2["id"], "assetRole": "cg_screenshot"},
        )
        bind2_item = dup_bind2.json()["items"][0]
        assert bind2_item["duplicate"] is True
        assert bind2_item["bindingAdded"] is True
        assert {b["entityId"] for b in bind2_item["asset"]["entities"]} == {
            char_a1["id"],
            char_a2["id"],
        }

        # Still only 1 asset file and 1 thumb file on disk in Game A.
        dir_a = settings.data_dir / "games" / game_a["id"]
        assert len(list((dir_a / "assets").iterdir())) == 1
        assert len(list((dir_a / "thumbs").iterdir())) == 1

        # 6. Uploading the exact same image bytes into Game B creates an isolated asset in Game B.
        in_game_b = client.post(
            f"/api/v1/games/{game_b['id']}/assets/upload",
            files=[("files", ("group_cg.png", cg_bytes, "image/png"))],
        )
        assert in_game_b.status_code == 200
        b_item = in_game_b.json()["items"][0]
        assert b_item["status"] == "created"
        assert b_item["duplicate"] is False
        assert b_item["asset"]["id"] != asset_id

        # Cross-game asset lookup is strictly 404.
        cross_res = client.get(f"/api/v1/games/{game_b['id']}/assets/{asset_id}")
        assert cross_res.status_code == 404
        assert cross_res.json()["error"]["code"] == "ASSET_NOT_FOUND"


def test_multi_entity_bindings_filtering_pagination_and_batch_operations(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game = _create_game(client, "仙舟志", "xianzhou")
        game_id = game["id"]
        hero = _create_entity(client, game_id, entity_type="character", name="丹恒")
        ally = _create_entity(client, game_id, entity_type="character", name="三月七")
        scene = _create_entity(client, game_id, entity_type="scene", name="星槎海中枢")

        img1 = _make_image_bytes(fmt="PNG", size=(500, 700), color=(20, 60, 70, 255))
        img2 = _make_image_bytes(fmt="PNG", size=(800, 450), color=(90, 40, 60, 255))
        img3 = _make_image_bytes(fmt="PNG", size=(600, 600), color=(40, 90, 50, 255))

        up = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[
                ("files", ("portrait_danheng.png", img1, "image/png")),
                ("files", ("multi_cg.png", img2, "image/png")),
                ("files", ("unassigned_prop.png", img3, "image/png")),
            ],
        )
        assert up.status_code == 200
        a1, a2, a3 = [item["asset"]["id"] for item in up.json()["items"]]

        # Bind multi_cg (a2) to hero + ally + scene simultaneously, plus two roles for hero.
        put_res = client.put(
            f"/api/v1/games/{game_id}/assets/{a2}/entities",
            json={
                "bindings": [
                    {
                        "entityId": hero["id"],
                        "assetRole": "cg_screenshot",
                        "note": "前景持枪",
                        "sortOrder": 0,
                    },
                    {
                        "entityId": hero["id"],
                        "assetRole": "battle_damaged",
                        "note": "衣袖破损细节",
                        "sortOrder": 1,
                    },
                    {
                        "entityId": ally["id"],
                        "assetRole": "cg_screenshot",
                        "note": "右侧拉弓",
                        "sortOrder": 2,
                    },
                    {
                        "entityId": scene["id"],
                        "assetRole": "scene_ref",
                        "note": "港口夜景背景",
                        "sortOrder": 3,
                    },
                ]
            },
        )
        assert put_res.status_code == 200, put_res.text
        a2_detail = put_res.json()
        assert len(a2_detail["entities"]) == 4

        # Duplicate (entityId, assetRole) pair rejected with 422.
        dup_put = client.put(
            f"/api/v1/games/{game_id}/assets/{a2}/entities",
            json={
                "bindings": [
                    {"entityId": hero["id"], "assetRole": "cg_screenshot"},
                    {"entityId": hero["id"], "assetRole": "cg_screenshot"},
                ]
            },
        )
        assert dup_put.status_code == 422

        # PATCH metadata (originalName, tags, vlmCaption).
        patch_res = client.patch(
            f"/api/v1/games/{game_id}/assets/{a1}",
            json={
                "originalName": "丹恒_默认立绘.png",
                "tags": ["立绘", "冷色调"],
                "vlmCaption": "黑发青衣手持长枪的冷静青年，冷青背光。",
            },
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["originalName"] == "丹恒_默认立绘.png"
        assert patch_res.json()["tags"] == ["立绘", "冷色调"]
        assert "长枪" in patch_res.json()["vlmCaption"]

        # Batch bind a1 & a2 to hero as default_portrait (additive: keeps a2's existing bindings!).
        batch_bind = client.post(
            f"/api/v1/games/{game_id}/assets/batch-entities",
            json={
                "assetIds": [a1, a2],
                "entityId": hero["id"],
                "assetRole": "default_portrait",
                "note": "批量整理",
            },
        )
        assert batch_bind.status_code == 200
        assert batch_bind.json()["addedBindingCount"] == 2
        assert batch_bind.json()["skippedCount"] == 0

        # Running same batch bind again skips both cleanly.
        batch_bind_repeat = client.post(
            f"/api/v1/games/{game_id}/assets/batch-entities",
            json={
                "assetIds": [a1, a2],
                "entityId": hero["id"],
                "assetRole": "default_portrait",
            },
        )
        assert batch_bind_repeat.json()["addedBindingCount"] == 0
        assert batch_bind_repeat.json()["skippedCount"] == 2

        # Verify a2 kept all 4 original bindings + 1 new binding = 5.
        a2_after = client.get(f"/api/v1/games/{game_id}/assets/{a2}").json()
        assert len(a2_after["entities"]) == 5

        # Batch update tags (add + remove).
        batch_tags = client.post(
            f"/api/v1/games/{game_id}/assets/batch-tags",
            json={
                "assetIds": [a1, a2, a3],
                "addTags": ["仙舟篇", "精选"],
                "removeTags": ["冷色调"],
            },
        )
        assert batch_tags.status_code == 200
        assert batch_tags.json()["updatedCount"] == 3
        a1_after = client.get(f"/api/v1/games/{game_id}/assets/{a1}").json()
        assert a1_after["tags"] == ["立绘", "仙舟篇", "精选"]

        # Filtering tests:
        # 1) Unassigned filter -> returns only a3.
        unassigned = client.get(
            f"/api/v1/games/{game_id}/assets",
            params={"entityId": "unassigned"},
        ).json()
        assert unassigned["total"] == 1
        assert unassigned["unassignedCount"] == 1
        assert unassigned["totalAll"] == 3
        assert unassigned["items"][0]["id"] == a3

        # 2) Entity + assetRole filter -> hero + battle_damaged returns only a2.
        by_entity_role = client.get(
            f"/api/v1/games/{game_id}/assets",
            params={"entityId": hero["id"], "assetRole": "battle_damaged"},
        ).json()
        assert [item["id"] for item in by_entity_role["items"]] == [a2]

        # 3) Tag filter + keyword q matching entity name/caption.
        by_tag_and_q = client.get(
            f"/api/v1/games/{game_id}/assets",
            params={"tag": "精选", "q": "港口夜景"},
        ).json()
        assert [item["id"] for item in by_tag_and_q["items"]] == [a2]

        # 4) Pagination.
        page1 = client.get(
            f"/api/v1/games/{game_id}/assets",
            params={"page": 1, "pageSize": 2},
        ).json()
        page2 = client.get(
            f"/api/v1/games/{game_id}/assets",
            params={"page": 2, "pageSize": 2},
        ).json()
        assert page1["total"] == 3
        assert len(page1["items"]) == 2
        assert len(page2["items"]) == 1
        assert {i["id"] for i in page1["items"]}.isdisjoint({i["id"] for i in page2["items"]})

        # Verify EntityDetail endpoint reflects bound assets & fallback cover.
        hero_detail = client.get(f"/api/v1/games/{game_id}/entities/{hero['id']}").json()
        assert hero_detail["assetCount"] == 2
        assert hero_detail["effectiveCoverAssetId"] in {a1, a2}


def test_covers_and_cascading_cleanup_on_single_and_batch_delete(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        game_a = _create_game(client, "封面测试 A", "cover-a")
        game_b = _create_game(client, "封面测试 B", "cover-b")
        entity = _create_entity(client, game_a["id"], entity_type="character", name="主角")

        img1 = _make_image_bytes(fmt="PNG", size=(500, 500), color=(100, 20, 30, 255))
        img2 = _make_image_bytes(fmt="PNG", size=(500, 500), color=(20, 100, 30, 255))
        img3 = _make_image_bytes(fmt="PNG", size=(500, 500), color=(20, 30, 100, 255))

        up = client.post(
            f"/api/v1/games/{game_a['id']}/assets/upload",
            files=[
                ("files", ("cover1.png", img1, "image/png")),
                ("files", ("cover2.png", img2, "image/png")),
                ("files", ("cover3.png", img3, "image/png")),
            ],
            data={"entityId": entity["id"], "assetRole": "default_portrait"},
        )
        a1, a2, a3 = [item["asset"] for item in up.json()["items"]]

        # Set a1 as both Entity cover AND Game A cover.
        ent_patch = client.patch(
            f"/api/v1/games/{game_a['id']}/entities/{entity['id']}",
            json={"coverAssetId": a1["id"]},
        )
        assert ent_patch.status_code == 200
        assert ent_patch.json()["coverAssetId"] == a1["id"]

        game_patch = client.patch(
            f"/api/v1/games/{game_a['id']}",
            json={"coverAssetId": a1["id"]},
        )
        assert game_patch.status_code == 200
        assert game_patch.json()["coverAssetId"] == a1["id"]

        # Cross-game coverAssetId is rejected with 404 ASSET_NOT_FOUND.
        cross_cover = client.patch(
            f"/api/v1/games/{game_b['id']}",
            json={"coverAssetId": a1["id"]},
        )
        assert cross_cover.status_code == 404
        assert cross_cover.json()["error"]["code"] == "ASSET_NOT_FOUND"

        # Asset detail reports cover status accurately.
        a1_detail = client.get(f"/api/v1/games/{game_a['id']}/assets/{a1['id']}").json()
        assert a1_detail["isGameCover"] is True
        assert a1_detail["coverEntityIds"] == [entity["id"]]
        assert a1_detail["entities"][0]["isEntityCover"] is True

        # Delete a1 -> removes disk files, clears entity cover AND game cover!
        dir_a = settings.data_dir / "games" / game_a["id"]
        assert (dir_a / "assets" / a1["storageName"]).is_file()
        assert (dir_a / "thumbs" / a1["thumbName"]).is_file()

        del_res = client.delete(f"/api/v1/games/{game_a['id']}/assets/{a1['id']}")
        assert del_res.status_code == 200
        assert del_res.json() == {"deleted": True, "id": a1["id"]}
        assert not (dir_a / "assets" / a1["storageName"]).exists()
        assert not (dir_a / "thumbs" / a1["thumbName"]).exists()

        # Game cover cleared; entity explicit cover cleared and falls back to remaining bound asset.
        game_after = client.get(f"/api/v1/games/{game_a['id']}").json()
        assert game_after["coverAssetId"] is None
        assert game_after["stats"]["assetCount"] == 2

        entity_after = client.get(f"/api/v1/games/{game_a['id']}/entities/{entity['id']}").json()
        assert entity_after["coverAssetId"] is None
        assert entity_after["effectiveCoverAssetId"] in {a2["id"], a3["id"]}
        assert entity_after["assetCount"] == 2

        # Set a2 as Game cover and batch-delete [a2, a3, unknown].
        assert (
            client.patch(
                f"/api/v1/games/{game_a['id']}",
                json={"coverAssetId": a2["id"]},
            ).status_code
            == 200
        )
        unknown_id = str(uuid.uuid4())
        batch_del = client.post(
            f"/api/v1/games/{game_a['id']}/assets/batch-delete",
            json={"assetIds": [a2["id"], a3["id"], unknown_id]},
        )
        assert batch_del.status_code == 200
        batch_body = batch_del.json()
        assert batch_body["deletedCount"] == 2
        assert set(batch_body["deletedIds"]) == {a2["id"], a3["id"]}
        assert batch_body["missingAssetIds"] == [unknown_id]

        assert list((dir_a / "assets").iterdir()) == []
        assert list((dir_a / "thumbs").iterdir()) == []
        assert client.get(f"/api/v1/games/{game_a['id']}").json()["coverAssetId"] is None
        final_entity = client.get(f"/api/v1/games/{game_a['id']}/entities/{entity['id']}").json()
        assert final_entity["assetCount"] == 0
        assert final_entity["effectiveCoverAssetId"] is None
