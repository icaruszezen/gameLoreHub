"""Tests for async VLM tagging queue, assets_vec, semantic search, and vector reindex."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.services.image_processing import prepare_image_for_vlm
from app.services.model_client import parse_vlm_output


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def _make_image_bytes(
    *,
    fmt: str = "PNG",
    size: tuple[int, int] = (400, 300),
    color: tuple[int, ...] = (30, 80, 120, 255),
    mode: str = "RGBA",
) -> bytes:
    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _create_game(
    client: TestClient,
    name: str,
    *,
    slug: str | None = None,
    art_style_anchor: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": name, "artStyleAnchor": art_style_anchor}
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
    aliases: list[str] | None = None,
) -> dict[str, Any]:
    res = client.post(
        f"/api/v1/games/{game_id}/entities",
        json={"type": entity_type, "name": name, "aliases": aliases or []},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _configure_models(
    client: TestClient,
    *,
    emb_dim: int | None = 4,
    emb_model: str = "mock-emb-v1",
    vlm_concurrency: int = 2,
    vlm_model: str = "mock-vlm-v1",
    enable_vlm: bool = True,
    enable_embedding: bool = True,
) -> None:
    payload: dict[str, Any] = {}
    if enable_embedding:
        payload["embedding"] = {
            "baseUrl": "https://mock.local/v1",
            "apiKey": "sk-mock-emb",
            "model": emb_model,
            "dimensions": emb_dim,
        }
    else:
        payload["embedding"] = {
            "baseUrl": "",
            "apiKey": "",
            "model": "",
            "dimensions": None,
        }
    if enable_vlm:
        payload["vlm"] = {
            "baseUrl": "https://mock.local/v1",
            "apiKey": "sk-mock-vlm",
            "model": vlm_model,
            "concurrency": vlm_concurrency,
        }
    else:
        payload["vlm"] = {
            "baseUrl": "",
            "apiKey": "",
            "model": "",
            "concurrency": 2,
        }
    res = client.put("/api/v1/settings/models", json=payload)
    assert res.status_code == 200, res.text


def _wait_for_job(
    client: TestClient,
    game_id: str,
    job_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        assert res.status_code == 200, res.text
        last = res.json()
        if last["status"] in ("done", "error", "cancelled"):
            return last
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for job {job_id}, last={last}")


def _semantic_vector(text: str, dim: int = 4) -> list[float]:
    """Deterministic keyword-bucket vector so semantic cosine search is completely predictable."""
    buckets = [
        ("雨夜", "古街", "背影", "雨天", "灯笼", "青石板", "夜景"),
        ("白发", "持剑", "剑客", "长剑", "银发", "立绘", "玄霜", "凌霄"),
        ("神庙", "废墟", "石柱", "荒漠", "遗迹", "黄沙"),
        ("火焰", "机甲", "烈焰", "熔岩", "红光", "战损"),
    ]
    vec = [0.05] * dim
    for idx, keywords in enumerate(buckets):
        target_slot = idx % dim
        for kw in keywords:
            if kw in text:
                vec[target_slot] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def _extract_rgb_sample_from_vlm_request(body: dict[str, Any]) -> tuple[int, int, int]:
    """Decode the sent JPEG data URI in a VLM request and read its center pixel RGB."""
    messages = body.get("messages", [])
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    url = part["image_url"]["url"]
                    assert url.startswith("data:image/jpeg;base64,"), url[:40]
                    raw = base64.b64decode(url.split(",", 1)[1])
                    with Image.open(io.BytesIO(raw)) as img:
                        w, h = img.size
                        assert max(w, h) <= 1024
                        assert img.mode == "RGB"
                        px = img.getpixel((w // 2, h // 2))
                        assert isinstance(px, tuple)
                        return int(px[0]), int(px[1]), int(px[2])
    raise AssertionError("No image_url part found in VLM payload")


class _MockModelState:
    def __init__(self) -> None:
        self.vlm_calls = 0
        self.emb_calls = 0
        self.in_flight_vlm = 0
        self.max_in_flight_vlm = 0
        self.vlm_delay: float = 0.0
        self.fail_red_vlm: bool = False
        self.fail_embedding: bool = False
        self.emb_dim: int = 4
        self.plain_text_vlm: bool = False
        self.seen_user_prompts: list[str] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8"))

        if path.endswith("/embeddings"):
            self.emb_calls += 1
            if self.fail_embedding:
                return httpx.Response(
                    503,
                    json={"error": {"message": "embedding upstream unavailable"}},
                )
            raw_input = body["input"]
            texts = raw_input if isinstance(raw_input, list) else [raw_input]
            dim = self.emb_dim
            data = [
                {
                    "object": "embedding",
                    "index": idx,
                    "embedding": _semantic_vector(str(text), dim=dim),
                }
                for idx, text in enumerate(texts)
            ]
            return httpx.Response(200, json={"object": "list", "data": data})

        if path.endswith("/chat/completions"):
            self.vlm_calls += 1
            self.in_flight_vlm += 1
            self.max_in_flight_vlm = max(self.max_in_flight_vlm, self.in_flight_vlm)
            try:
                if self.vlm_delay > 0:
                    await asyncio.sleep(self.vlm_delay)

                for msg in body.get("messages", []):
                    if msg.get("role") == "user" and isinstance(msg.get("content"), list):
                        for part in msg["content"]:
                            if part.get("type") == "text":
                                self.seen_user_prompts.append(str(part["text"]))

                r, g, b = _extract_rgb_sample_from_vlm_request(body)
                if self.fail_red_vlm and r > 180 and g < 80 and b < 80:
                    return httpx.Response(
                        500,
                        json={"error": {"message": "simulated VLM inference failure"}},
                    )

                if r > 180 and g < 80:
                    caption = "炽热熔岩与火焰光影中的重装机甲战士战损特写，红光强烈。"
                    tags = ["火焰", "机甲", "战损"]
                elif g > 180 and r < 80:
                    caption = "古代神庙废墟与风化石柱的远景概念原画，黄沙漫天。"
                    tags = ["神庙", "废墟", "远景"]
                elif b > 180 and r < 80:
                    caption = "细雨绵绵的雨夜古街，青石板倒映灯笼暖光，黑衣旅人背影。"
                    tags = ["雨夜", "古街", "背影"]
                else:
                    caption = "二次元赛璐璐立绘，白发角色手持银色长剑，神态冷峻。"
                    tags = ["白发", "持剑", "立绘"]

                if self.plain_text_vlm:
                    content = caption
                else:
                    content = json.dumps(
                        {"caption": caption, "tags": tags},
                        ensure_ascii=False,
                    )
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-mock",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": content},
                            }
                        ],
                    },
                )
            finally:
                self.in_flight_vlm -= 1

        return httpx.Response(404, json={"error": {"message": f"unknown path {path}"}})


def test_vlm_image_preprocessing_and_output_parsing(tmp_path: Path) -> None:
    # 2400x1200 transparent RGBA PNG -> downscaled <=1024px RGB JPEG with mid-gray alpha matte.
    img = Image.new("RGBA", (2400, 1200), (0, 0, 0, 0))
    for x in range(1000, 1400):
        for y in range(400, 800):
            img.putpixel((x, y), (255, 255, 255, 255))
    src_path = tmp_path / "large_alpha.png"
    img.save(src_path, format="PNG")

    jpeg_bytes = prepare_image_for_vlm(src_path, max_edge=1024)
    with Image.open(io.BytesIO(jpeg_bytes)) as out:
        assert out.format == "JPEG"
        assert out.mode == "RGB"
        assert out.size == (1024, 512)
        # Transparent corner composited onto mid-gray (~128, 128, 128).
        corner = out.getpixel((10, 10))
        assert isinstance(corner, tuple)
        assert all(115 <= ch <= 140 for ch in corner)

    # JSON output, fenced JSON, and plain-text fallback parsing.
    parsed_json = parse_vlm_output(
        '{"caption": "雨夜古街背影", "tags": ["雨夜", "#古街", "雨夜"]}',
        model="m1",
    )
    assert parsed_json.structured is True
    assert parsed_json.caption == "雨夜古街背影"
    assert parsed_json.suggested_tags == ["雨夜", "古街"]

    parsed_fenced = parse_vlm_output(
        '```json\n{"caption": "白发持剑立绘", "tags": ["白发", "持剑"]}\n```',
        model="m1",
    )
    assert parsed_fenced.structured is True
    assert parsed_fenced.suggested_tags == ["白发", "持剑"]

    parsed_plain = parse_vlm_output("这是一张水墨风古城远景画。", model="m1")
    assert parsed_plain.structured is False
    assert parsed_plain.caption == "这是一张水墨风古城远景画。"
    assert parsed_plain.suggested_tags == []


def test_auto_vlm_upload_concurrency_partial_failure_retry_and_semantic_search(
    tmp_path: Path,
) -> None:
    state = _MockModelState()
    state.vlm_delay = 0.04
    state.fail_red_vlm = True
    transport = httpx.MockTransport(state.handle)
    app = create_app(_make_settings(tmp_path), model_transport=transport)

    with TestClient(app) as client:
        _configure_models(client, emb_dim=4, vlm_concurrency=2)
        game = _create_game(
            client,
            "苍穹剑影",
            slug="sky-blade",
            art_style_anchor="国风厚涂与二次元立绘融合",
        )
        game_id = game["id"]
        hero = _create_entity(
            client,
            game_id,
            entity_type="character",
            name="凌霄",
            aliases=["白衣剑客"],
        )

        # Upload 4 distinct images with autoVlm=True (blue=rain street, white=white-hair sword,
        # green=temple ruins, red=fire mech which fails on first pass).
        blue_img = _make_image_bytes(size=(1600, 900), color=(20, 40, 220, 255))
        white_img = _make_image_bytes(size=(800, 1200), color=(235, 235, 235, 255))
        green_img = _make_image_bytes(size=(1200, 800), color=(20, 220, 40, 255))
        red_img = _make_image_bytes(size=(900, 900), color=(230, 30, 30, 255))

        upload_res = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[
                ("files", ("rain_street.png", blue_img, "image/png")),
                ("files", ("hero_sword.png", white_img, "image/png")),
                ("files", ("temple_ruins.png", green_img, "image/png")),
                ("files", ("mech_fire.png", red_img, "image/png")),
            ],
            data={
                "tags": json.dumps(["手工初始标签"], ensure_ascii=False),
                "autoVlm": "true",
            },
        )
        assert upload_res.status_code == 200, upload_res.text
        upload_body = upload_res.json()
        assert upload_body["createdCount"] == 4
        assert upload_body["vlmJobId"] is not None
        assert upload_body["vlmWarning"] is None

        job = _wait_for_job(client, game_id, upload_body["vlmJobId"])
        assert job["status"] == "done"
        assert job["total"] == 4
        assert job["done"] == 3
        assert job["failed"] == 1
        assert len(job["errors"]) == 1
        assert len(job["failedAssetIds"]) == 1
        assert "simulated VLM inference failure" in job["errors"][0]["error"]
        # Concurrency cap of 2 must be strictly respected.
        assert state.max_in_flight_vlm <= 2

        by_name = {item["filename"]: item["asset"]["id"] for item in upload_body["items"]}
        rain_id = by_name["rain_street.png"]
        sword_id = by_name["hero_sword.png"]
        ruins_id = by_name["temple_ruins.png"]
        mech_id = by_name["mech_fire.png"]

        # Verify manual initial tag was preserved AND VLM suggested tags were merged additively.
        rain_detail = client.get(f"/api/v1/games/{game_id}/assets/{rain_id}").json()
        assert rain_detail["vlmStatus"] == "done"
        assert "雨夜古街" in rain_detail["vlmCaption"]
        assert "手工初始标签" in rain_detail["tags"]
        assert "雨夜" in rain_detail["tags"]

        # Failed asset records clear vlmError without blocking siblings.
        mech_detail = client.get(f"/api/v1/games/{game_id}/assets/{mech_id}").json()
        assert mech_detail["vlmStatus"] == "error"
        assert "simulated VLM inference failure" in (mech_detail["vlmError"] or "")

        # Batch VLM with force=False skips the 3 done assets and retries only the failed one.
        state.fail_red_vlm = False
        batch_skip = client.post(
            f"/api/v1/games/{game_id}/assets/vlm-batch",
            json={"assetIds": [rain_id, sword_id, ruins_id, mech_id], "force": False},
        )
        assert batch_skip.status_code == 200, batch_skip.text
        bs_body = batch_skip.json()
        assert bs_body["skippedDoneCount"] == 3
        assert bs_body["queuedCount"] == 1
        assert bs_body["queuedAssetIds"] == [mech_id]
        retry_job = _wait_for_job(client, game_id, bs_body["jobId"])
        assert retry_job["status"] == "done"
        assert retry_job["done"] == 1
        assert retry_job["failed"] == 0

        # Duplicate upload with autoVlm=True skips already-done asset cleanly.
        dup_res = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[("files", ("rain_dup.png", blue_img, "image/png"))],
            data={"autoVlm": "true"},
        )
        assert dup_res.status_code == 200, dup_res.text
        assert dup_res.json()["duplicateCount"] == 1
        assert dup_res.json()["vlmJobId"] is None

        # Semantic text-to-image search recalls the exact matching visual assets.
        search_rain = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "雨夜古街背影", "mode": "assets", "topK": 4},
        )
        assert search_rain.status_code == 200, search_rain.text
        rain_hits = search_rain.json()["assets"]
        assert len(rain_hits) == 4
        assert rain_hits[0]["asset"]["id"] == rain_id
        assert rain_hits[0]["score"] > 0.9

        search_sword = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "白发角色持剑", "mode": "assets", "topK": 4},
        )
        assert search_sword.status_code == 200, search_sword.text
        assert search_sword.json()["assets"][0]["asset"]["id"] == sword_id

        # Bind entity to sword_id -> immediately recomputes vector & enables entityId filtering.
        bind_res = client.put(
            f"/api/v1/games/{game_id}/assets/{sword_id}/entities",
            json={
                "bindings": [
                    {
                        "entityId": hero["id"],
                        "assetRole": "default_portrait",
                        "note": "第一章登场",
                        "sortOrder": 0,
                    }
                ]
            },
        )
        assert bind_res.status_code == 200, bind_res.text
        assert bind_res.json()["vectorSync"]["status"] == "synced"

        # Structured filter + semantic search: restrict to hero entity.
        filtered_search = client.post(
            f"/api/v1/games/{game_id}/search",
            json={
                "query": "雨夜古街",
                "mode": "assets",
                "topK": 10,
                "entityId": hero["id"],
                "assetRole": "default_portrait",
            },
        )
        assert filtered_search.status_code == 200, filtered_search.text
        assert [h["asset"]["id"] for h in filtered_search.json()["assets"]] == [sword_id]

        # Force re-tag on sword_id confirms weak context (game art style + bound entity) is passed.
        prev_prompt_count = len(state.seen_user_prompts)
        retag_res = client.post(
            f"/api/v1/games/{game_id}/assets/vlm-batch",
            json={"assetIds": [sword_id], "force": True},
        )
        assert retag_res.status_code == 200, retag_res.text
        _wait_for_job(client, game_id, retag_res.json()["jobId"])
        new_prompt = state.seen_user_prompts[prev_prompt_count]
        assert "凌霄" in new_prompt
        assert "国风厚涂与二次元立绘融合" in new_prompt

        # Manual refinement of vlmCaption & tags takes effect IMMEDIATELY in semantic search.
        patch_res = client.patch(
            f"/api/v1/games/{game_id}/assets/{ruins_id}",
            json={
                "vlmCaption": "雨夜古街青石板上的灯笼倒影与孤身背影",
                "tags": ["雨夜", "古街", "手工精修"],
            },
        )
        assert patch_res.status_code == 200, patch_res.text
        assert patch_res.json()["vectorSync"]["status"] == "synced"

        after_edit = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "雨夜古街背影", "mode": "assets", "topK": 2, "tags": ["手工精修"]},
        )
        assert after_edit.status_code == 200, after_edit.text
        assert len(after_edit.json()["assets"]) == 1
        assert after_edit.json()["assets"][0]["asset"]["id"] == ruins_id

        # Deleting an asset also removes its vector row cleanly from assets_vec.
        del_res = client.delete(f"/api/v1/games/{game_id}/assets/{ruins_id}")
        assert del_res.status_code == 200
        list_after = client.get(f"/api/v1/games/{game_id}/assets").json()
        assert list_after["indexedAssetCount"] == 3

        # Entity rename automatically refreshes bound assets' vectors; other games stay isolated.
        rename_res = client.patch(
            f"/api/v1/games/{game_id}/entities/{hero['id']}",
            json={"name": "神庙守卫"},
        )
        assert rename_res.status_code == 200
        other_game = _create_game(client, "独立隔离游戏")
        other_search = client.post(
            f"/api/v1/games/{other_game['id']}/search",
            json={"query": "雨夜古街", "mode": "assets"},
        )
        assert other_search.status_code == 200
        assert other_search.json()["assets"] == []


def test_only_failed_retry_and_vector_only_failure_healed_by_reindex(tmp_path: Path) -> None:
    state = _MockModelState()
    state.fail_embedding = True
    transport = httpx.MockTransport(state.handle)
    app = create_app(_make_settings(tmp_path), model_transport=transport)

    with TestClient(app) as client:
        # Leave embedding dimensions blank to test auto-init later too.
        _configure_models(client, emb_dim=None, vlm_concurrency=2)
        game = _create_game(client, "星穹测试")
        game_id = game["id"]

        img = _make_image_bytes(color=(20, 40, 220, 255))
        up = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[("files", ("rain.png", img, "image/png"))],
            data={"autoVlm": "true"},
        )
        assert up.status_code == 200, up.text
        asset_id = up.json()["items"][0]["asset"]["id"]
        job = _wait_for_job(client, game_id, up.json()["vlmJobId"])
        assert job["status"] == "error"
        assert job["failed"] == 1

        # Costly VLM caption & tags MUST be preserved even though Embedding failed!
        detail = client.get(f"/api/v1/games/{game_id}/assets/{asset_id}").json()
        assert detail["vlmStatus"] == "error"
        assert "雨夜古街" in detail["vlmCaption"]
        assert "雨夜" in detail["tags"]
        assert "VLM 画面描述已保存，但向量写入失败" in (detail["vlmError"] or "")

        # Now Embedding recovers: running /reindex rebuilds vectors AND heals vector-only error!
        state.fail_embedding = False
        reindex_res = client.post(f"/api/v1/games/{game_id}/reindex")
        assert reindex_res.status_code == 200, reindex_res.text
        r_job = _wait_for_job(client, game_id, reindex_res.json()["jobId"])
        assert r_job["status"] == "done"
        assert r_job["done"] == 1

        healed = client.get(f"/api/v1/games/{game_id}/assets/{asset_id}").json()
        assert healed["vlmStatus"] == "done"
        assert healed["vlmError"] is None

        # onlyFailed=True when no failed assets remain returns clean 0-queued summary.
        retry_none = client.post(
            f"/api/v1/games/{game_id}/assets/vlm-batch",
            json={"onlyFailed": True},
        )
        assert retry_none.status_code == 200
        assert retry_none.json()["queuedCount"] == 0
        assert retry_none.json()["jobId"] is None


def test_dimension_mismatch_protection_non_silent_edit_and_reindex_recovery(
    tmp_path: Path,
) -> None:
    state = _MockModelState()
    state.emb_dim = 4
    transport = httpx.MockTransport(state.handle)
    app = create_app(_make_settings(tmp_path), model_transport=transport)

    with TestClient(app) as client:
        # Start with Embedding unconfigured -> editing metadata saves cleanly + warns non-silently.
        _configure_models(client, enable_embedding=False, enable_vlm=False)
        game = _create_game(client, "维度隔离测试")
        game_id = game["id"]

        img = _make_image_bytes(color=(20, 40, 220, 255))
        up = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[("files", ("scene.png", img, "image/png"))],
            data={"autoVlm": "true"},
        )
        assert up.status_code == 200, up.text
        assert up.json()["vlmWarning"] is not None
        asset_id = up.json()["items"][0]["asset"]["id"]

        patch_unconf = client.patch(
            f"/api/v1/games/{game_id}/assets/{asset_id}",
            json={"vlmCaption": "雨夜古街灯笼", "tags": ["雨夜"]},
        )
        assert patch_unconf.status_code == 200, patch_unconf.text
        assert patch_unconf.json()["vlmCaption"] == "雨夜古街灯笼"
        assert patch_unconf.json()["vectorSync"]["status"] == "unconfigured"

        # Configure 4D Embedding (dimensions omitted -> auto-initialized on first write).
        _configure_models(client, emb_dim=None, vlm_concurrency=2)
        patch_sync = client.patch(
            f"/api/v1/games/{game_id}/assets/{asset_id}",
            json={"tags": ["雨夜", "古街"]},
        )
        assert patch_sync.status_code == 200
        assert patch_sync.json()["vectorSync"]["status"] == "synced"

        listed_4d = client.get(f"/api/v1/games/{game_id}/assets").json()
        assert listed_4d["indexStatus"] == "ready"
        assert listed_4d["embeddingDim"] == 4
        assert listed_4d["indexedAssetCount"] == 1

        # Switch global Embedding to 8D -> must detect mismatch cleanly everywhere.
        state.emb_dim = 8
        _configure_models(client, emb_dim=8, emb_model="mock-emb-8d")

        listed_mismatch = client.get(f"/api/v1/games/{game_id}/assets").json()
        assert listed_mismatch["indexStatus"] == "dim_mismatch"
        assert listed_mismatch["embeddingDim"] == 4
        assert listed_mismatch["globalEmbeddingDim"] == 8

        search_err = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "雨夜古街", "mode": "assets"},
        )
        assert search_err.status_code == 409
        assert search_err.json()["error"]["code"] == "EMBEDDING_DIM_MISMATCH"

        patch_mismatch = client.patch(
            f"/api/v1/games/{game_id}/assets/{asset_id}",
            json={"vlmCaption": "雨夜古街青石板"},
        )
        assert patch_mismatch.status_code == 200
        assert patch_mismatch.json()["vlmCaption"] == "雨夜古街青石板"
        assert patch_mismatch.json()["vectorSync"]["status"] == "dim_mismatch"

        # Rebuild vector index at 8D -> search & list recover immediately.
        reindex_res = client.post(f"/api/v1/games/{game_id}/reindex")
        assert reindex_res.status_code == 200, reindex_res.text
        r_job = _wait_for_job(client, game_id, reindex_res.json()["jobId"])
        assert r_job["status"] == "done"
        assert r_job["done"] == 1

        listed_8d = client.get(f"/api/v1/games/{game_id}/assets").json()
        assert listed_8d["indexStatus"] == "ready"
        assert listed_8d["embeddingDim"] == 8
        assert listed_8d["indexedAssetCount"] == 1

        search_ok = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "雨夜古街", "mode": "assets"},
        )
        assert search_ok.status_code == 200, search_ok.text
        assert search_ok.json()["assets"][0]["asset"]["id"] == asset_id
        assert search_ok.json()["meta"]["embeddingDim"] == 8


def test_job_cancel_restart_recovery_and_game_delete_isolation(tmp_path: Path) -> None:
    state = _MockModelState()
    state.vlm_delay = 0.25
    transport = httpx.MockTransport(state.handle)
    settings = _make_settings(tmp_path)
    app = create_app(settings, model_transport=transport)

    game_a_id: str
    game_b_id: str
    stale_job_id = str(uuid.uuid4())
    stale_asset_id: str

    with TestClient(app) as client:
        _configure_models(client, emb_dim=4, vlm_concurrency=1)
        game_a = _create_game(client, "游戏A")
        game_b = _create_game(client, "游戏B")
        game_a_id = game_a["id"]
        game_b_id = game_b["id"]

        # Upload 3 images to Game A and cancel mid-flight.
        imgs = [
            _make_image_bytes(color=(10 * i, 50, 200, 255))
            for i in range(1, 4)
        ]
        up_a = client.post(
            f"/api/v1/games/{game_a_id}/assets/upload",
            files=[("files", (f"a_{idx}.png", b, "image/png")) for idx, b in enumerate(imgs)],
            data={"autoVlm": "true"},
        )
        assert up_a.status_code == 200
        job_a_id = up_a.json()["vlmJobId"]

        cancel_res = client.post(f"/api/v1/games/{game_a_id}/jobs/{job_a_id}/cancel")
        assert cancel_res.status_code == 200, cancel_res.text
        assert cancel_res.json()["status"] == "cancelled"

        # No assets in Game A should stay stuck in queued or running.
        assets_a = client.get(f"/api/v1/games/{game_a_id}/assets").json()["items"]
        assert all(item["vlmStatus"] not in ("queued", "running") for item in assets_a)

        # Start another slow VLM job on Game A and immediately delete Game A -> must clean cleanly.
        re_job = client.post(
            f"/api/v1/games/{game_a_id}/assets/vlm-batch",
            json={"assetIds": [item["id"] for item in assets_a], "force": True},
        )
        assert re_job.status_code == 200
        del_game = client.delete(f"/api/v1/games/{game_a_id}")
        assert del_game.status_code == 200, del_game.text
        assert not (settings.data_dir / "games" / game_a_id).exists()

        # Upload an asset to Game B without VLM so we can simulate a crashed process state.
        up_b = client.post(
            f"/api/v1/games/{game_b_id}/assets/upload",
            files=[("files", ("b_0.png", imgs[0], "image/png"))],
        )
        assert up_b.status_code == 200
        stale_asset_id = up_b.json()["items"][0]["asset"]["id"]

    # Inject stale running job & running asset into Game B's knowledge.db before app restart.
    db_path = settings.data_dir / "games" / game_b_id / "knowledge.db"
    conn = sqlite3.connect(str(db_path))
    try:
        now = "2026-01-01T00:00:00Z"
        conn.execute(
            """
            INSERT INTO jobs (
                id, type, status, total, done, failed,
                message, error_log, created_at, updated_at
            ) VALUES (?, 'vlm_batch', 'running', 1, 0, 0, '执行中', '', ?, ?)
            """,
            (stale_job_id, now, now),
        )
        conn.execute(
            "UPDATE assets SET vlm_status = 'running' WHERE id = ?",
            (stale_asset_id,),
        )
        conn.commit()
    finally:
        conn.close()

    # Restart app: first read on Game B auto-recovers stale job and asset to error state.
    app2 = create_app(settings, model_transport=transport)
    with TestClient(app2) as client2:
        recovered_job = client2.get(f"/api/v1/games/{game_b_id}/jobs/{stale_job_id}").json()
        assert recovered_job["status"] == "error"
        assert "服务重启" in recovered_job["message"]

        recovered_asset = client2.get(
            f"/api/v1/games/{game_b_id}/assets/{stale_asset_id}"
        ).json()
        assert recovered_asset["vlmStatus"] == "error"
        assert "服务重启" in (recovered_asset["vlmError"] or "")
