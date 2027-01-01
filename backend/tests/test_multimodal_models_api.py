"""Tests for local vLLM multimodal Embedding (WeMM) & Rerank (Qwen3-VL-Reranker) adaptation."""

from __future__ import annotations

import hashlib
import io
import json
import math
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.services.image_processing import (
    DEFAULT_MULTIMODAL_MAX_PIXELS,
    prepare_image_for_multimodal,
)


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def _make_png_bytes(
    *,
    width: int = 32,
    height: int = 32,
    color: tuple[int, int, int, int] = (200, 60, 40, 255),
) -> bytes:
    img = Image.new("RGBA", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _deterministic_vec(seed: str, dim: int = 8) -> list[float]:
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    raw = [((digest[i % len(digest)] / 255.0) * 2.0 - 1.0) for i in range(dim)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [round(v / norm, 6) for v in raw]


def _wait_for_job(
    client: TestClient,
    game_id: str,
    job_id: str,
    timeout: float = 10.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        assert res.status_code == 200
        last = res.json()
        if last["status"] in ("done", "error", "cancelled"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not complete in time: {last}")


def test_prepare_image_for_multimodal_respects_edge_and_one_megapixel_cap(tmp_path: Path) -> None:
    # A 2048x2048 square image with alpha channel would be 1024x1024 = 1,048,576 px
    # if only max_edge=1024 were applied, exceeding Qwen3-VL-Reranker's 1,003,520 px hard cap.
    img_path = tmp_path / "square_rgba.png"
    img_path.write_bytes(_make_png_bytes(width=2048, height=2048, color=(240, 240, 240, 128)))

    jpeg_bytes = prepare_image_for_multimodal(img_path)
    with Image.open(io.BytesIO(jpeg_bytes)) as out:
        assert out.format == "JPEG"
        assert out.mode == "RGB"
        w, h = out.size
        assert max(w, h) <= 1024
        assert w * h <= DEFAULT_MULTIMODAL_MAX_PIXELS
        assert w * h < 1_003_520


def test_multimodal_settings_persistence_and_probes(tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "payload": payload,
            }
        )
        url = str(request.url)
        if url == "http://127.0.0.1:8001/v1/embeddings":
            assert "messages" in payload
            assert "input" not in payload
            assert payload["encoding_format"] == "float"
            content = payload["messages"][0]["content"]
            types = [item["type"] for item in content]
            assert "image_url" in types and "text" in types
            dim = payload.get("dimensions", 4096)
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * dim}]})
        if url == "http://127.0.0.1:8002/rerank":
            assert payload["return_documents"] is False
            assert "instruction" in payload.get("chat_template_kwargs", {})
            assert isinstance(payload["documents"][0], dict)
            assert "content" in payload["documents"][0]
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": 0.92},
                        {"index": 1, "relevance_score": 0.05},
                    ]
                },
            )
        return httpx.Response(404, json={"message": f"unexpected url {url}"})

    app = create_app(_make_settings(tmp_path), probe_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        # Defaults remain backward-compatible.
        init = client.get("/api/v1/settings/models").json()
        assert init["embedding"]["protocol"] == "openai_compatible"
        assert init["embedding"]["concurrency"] == 8
        assert init["rerank"]["protocol"] == "standard"

        # Invalid protocol override for target is rejected cleanly with 422.
        bad_override = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {
                    "protocol": "standard",
                    "baseUrl": "http://127.0.0.1:8001",
                    "model": "WeMM-Embedding-9B",
                },
            },
        )
        assert bad_override.status_code == 422

        # Save vLLM multimodal Embedding + Rerank (using root URL http://127.0.0.1:8001).
        put_res = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "vllm_multimodal",
                    "baseUrl": "http://127.0.0.1:8001",
                    "apiKey": "sk-test-local001",
                    "model": "WeMM-Embedding-9B",
                    "dimensions": 1024,
                    "concurrency": 12,
                },
                "rerank": {
                    "enabled": True,
                    "protocol": "vllm_multimodal",
                    "baseUrl": "http://127.0.0.1:8002",
                    "apiKey": "sk-test-local001",
                    "model": "Qwen3-VL-Reranker-8B",
                },
            },
        )
        assert put_res.status_code == 200
        saved = put_res.json()
        assert saved["embedding"]["protocol"] == "vllm_multimodal"
        assert saved["embedding"]["concurrency"] == 12
        assert saved["embedding"]["dimensions"] == 1024
        assert saved["rerank"]["protocol"] == "vllm_multimodal"
        assert saved["rerank"]["enabled"] is True

        # Probe multimodal Embedding (normalizes http://127.0.0.1:8001 -> /v1/embeddings).
        emb_probe = client.post("/api/v1/settings/models/test", json={"target": "embedding"})
        assert emb_probe.status_code == 200
        emb_body = emb_probe.json()
        assert emb_body["ok"] is True
        assert emb_body["detectedDimensions"] == 1024
        assert emb_body["endpoint"] == "http://127.0.0.1:8001/v1/embeddings"

        # Probe multimodal Rerank (verifies return_documents=False & multimodal documents).
        rr_probe = client.post("/api/v1/settings/models/test", json={"target": "rerank"})
        assert rr_probe.status_code == 200
        rr_body = rr_probe.json()
        assert rr_body["ok"] is True
        assert rr_body["endpoint"] == "http://127.0.0.1:8002/rerank"
        assert len(captured) == 2
        assert captured[0]["auth"] == "Bearer sk-test-local001"
        assert captured[1]["auth"] == "Bearer sk-test-local001"


@pytest.mark.anyio
async def test_multimodal_embedding_indexing_rerank_and_mcp_e2e(tmp_path: Path) -> None:
    emb_requests: list[dict[str, Any]] = []
    rerank_requests: list[dict[str, Any]] = []
    fail_rerank = False

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        url = str(request.url)

        if url == "http://127.0.0.1:8001/v1/embeddings":
            emb_requests.append(payload)
            # WeMM strict rule: always messages, never raw input!
            assert "messages" in payload
            assert "input" not in payload
            assert payload["encoding_format"] == "float"
            assert payload["dimensions"] == 8

            content = payload["messages"][0]["content"]
            texts = [c["text"] for c in content if c["type"] == "text"]
            images = [c["image_url"]["url"] for c in content if c["type"] == "image_url"]
            combined = " ".join(texts)

            # Craft clear orthogonal vectors so recall order is deterministic.
            if "Instruct:" in combined and "Query:" in combined:
                if "冰霜" in combined or "雪原" in combined:
                    vec = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
                else:
                    vec = [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            elif images and not texts:
                # Bare image upload (no VLM caption, no tags, no bindings): still gets indexed!
                vec = [0.95, 0.31, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            elif images and texts:
                if "冰霜" in combined:
                    vec = [0.99, 0.14, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
                else:
                    vec = [0.85, 0.52, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            else:
                if "冰霜" in combined or "雪原" in combined:
                    vec = [0.98, 0.19, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
                else:
                    vec = _deterministic_vec(combined or "empty", dim=8)
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": vec}]})

        if url == "http://127.0.0.1:8002/rerank":
            rerank_requests.append(payload)
            if fail_rerank:
                return httpx.Response(503, json={"detail": "reranker restarting"})
            assert payload["return_documents"] is False
            assert "instruction" in payload.get("chat_template_kwargs", {})
            docs = payload["documents"]
            # Reverse-rank multimodal asset candidates to prove Rerank visibly reorders them!
            if docs and isinstance(docs[0], dict):
                results = [
                    {
                        "index": idx,
                        "relevance_score": round(0.2 + 0.7 * (idx / max(1, len(docs) - 1)), 4),
                    }
                    for idx in range(len(docs))
                ]
                results.sort(key=lambda r: r["relevance_score"], reverse=True)
            else:
                results = [
                    {"index": idx, "relevance_score": round(0.95 - idx * 0.1, 4)}
                    for idx in range(len(docs))
                ]
            return httpx.Response(200, json={"results": results[: payload.get("top_n", len(docs))]})

        return httpx.Response(404, json={"message": f"unexpected {url}"})

    app = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(handler))

    with TestClient(app) as client:
        # Configure local multimodal Embedding & Rerank.
        cfg_res = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "vllm_multimodal",
                    "baseUrl": "http://127.0.0.1:8001",
                    "apiKey": "sk-local",
                    "model": "WeMM-Embedding-9B",
                    "dimensions": 8,
                    "concurrency": 8,
                },
                "rerank": {
                    "enabled": True,
                    "protocol": "vllm_multimodal",
                    "baseUrl": "http://127.0.0.1:8002",
                    "apiKey": "sk-local",
                    "model": "Qwen3-VL-Reranker-8B",
                },
            },
        )
        assert cfg_res.status_code == 200

        game = client.post("/api/v1/games", json={"name": "霜境战纪"}).json()
        game_id = game["id"]
        assert game["stats"]["embeddingProtocol"] == "vllm_multimodal"

        # 1. Upload TWO bare images with autoVlm=False and NO tags/bindings/caption.
        # Under vllm_multimodal they MUST be immediately vectorized into assets_vec!
        img_a = _make_png_bytes(width=64, height=64, color=(40, 120, 220, 255))
        img_b = _make_png_bytes(width=64, height=64, color=(220, 90, 40, 255))
        up_res = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[
                ("files", ("frost_knight.png", img_a, "image/png")),
                ("files", ("flame_mage.png", img_b, "image/png")),
            ],
            data={"autoVlm": "false"},
        )
        assert up_res.status_code == 200
        up_body = up_res.json()
        assert up_body["createdCount"] == 2
        assert up_body["vectorSync"]["status"] == "synced"
        assert up_body["vectorSync"]["indexedCount"] == 2
        asset_a_id = up_body["items"][0]["asset"]["id"]
        asset_b_id = up_body["items"][1]["asset"]["id"]

        # Verify pure-image messages were sent (no text item, no Instruct).
        assert len(emb_requests) == 2
        for req in emb_requests:
            content = req["messages"][0]["content"]
            assert [c["type"] for c in content] == ["image_url"]
            assert content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")

        # Update asset_b with metadata -> recomputes [image_url, text] multimodal vector.
        patch_b = client.patch(
            f"/api/v1/games/{game_id}/assets/{asset_b_id}",
            json={"tags": ["火焰法师"], "vlmCaption": "红袍火焰法师立绘"},
        )
        assert patch_b.status_code == 200
        assert patch_b.json()["vectorSync"]["status"] == "synced"
        last_emb_content = emb_requests[-1]["messages"][0]["content"]
        assert [c["type"] for c in last_emb_content] == ["image_url", "text"]
        assert "火焰法师" in last_emb_content[1]["text"]
        assert "Instruct:" not in last_emb_content[1]["text"]

        # 2. Import Markdown lore doc -> chunk embeds via `messages` (text only, no Instruct).
        md_content = "# 冰霜雪原战役\n\n主角在极北冰霜雪原与古老骑士决战，寒风席卷整座废墟。\n"
        doc_res = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("frost_chapter.md", md_content.encode("utf-8"), "text/markdown"))],
            data={"category": "main_story"},
        )
        assert doc_res.status_code in (200, 201, 202)
        job = _wait_for_job(client, game_id, doc_res.json()["jobId"])
        assert job["status"] == "done"
        lore_doc_emb = emb_requests[-1]["messages"][0]["content"]
        assert [c["type"] for c in lore_doc_emb] == ["text"]
        assert "Instruct:" not in lore_doc_emb[0]["text"]

        # 3. Unified search (mode="all") -> Query uses `Instruct: ...\nQuery: ...`,
        #    AND both Lore Rerank (text) and Asset Rerank (multimodal image+text) execute!
        emb_before = len(emb_requests)
        rr_before = len(rerank_requests)
        search_res = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "冰霜雪原战斗", "mode": "all", "topK": 5},
        )
        assert search_res.status_code == 200
        sbody = search_res.json()
        assert sbody["meta"]["usedVector"] is True
        assert sbody["meta"]["usedRerank"] is True
        assert sbody["meta"]["usedAssetVector"] is True
        assert sbody["meta"]["usedAssetRerank"] is True
        assert len(sbody["lore"]) == 1
        assert len(sbody["assets"]) == 2
        assert sbody["assets"][0]["rerankScore"] is not None
        # Our mock reversed candidate order: asset_b (index 1 in vector recall) is promoted to top!
        assert sbody["assets"][0]["asset"]["id"] == asset_b_id
        assert sbody["assets"][0]["rerankScore"] == 0.9

        # Verify query embeddings carried `Instruct:` + `Query:`.
        new_embs = emb_requests[emb_before:]
        assert len(new_embs) == 2  # lore query + assets query
        for q_req in new_embs:
            q_text = q_req["messages"][0]["content"][0]["text"]
            assert q_text.startswith("Instruct: ")
            assert "\nQuery: 冰霜雪原战斗" in q_text

        # Verify asset rerank sent multimodal docs with image_url + return_documents=False.
        # Lore & asset reranks run concurrently in mode="all", so locate by payload shape.
        new_rrs = rerank_requests[rr_before:]
        assert len(new_rrs) == 2  # lore text rerank + asset multimodal rerank
        multimodal_rrs = [
            req for req in new_rrs if req["documents"] and isinstance(req["documents"][0], dict)
        ]
        assert len(multimodal_rrs) == 1
        asset_rr = multimodal_rrs[0]
        assert asset_rr["return_documents"] is False
        assert isinstance(asset_rr["documents"][0], dict)
        assert asset_rr["documents"][0]["content"][0]["type"] == "image_url"

        # 4. mode="assets" with useRerank=False skips multimodal Rerank cleanly.
        rr_before_skip = len(rerank_requests)
        no_rr_res = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "冰霜雪原战斗", "mode": "assets", "topK": 5, "useRerank": False},
        )
        assert no_rr_res.status_code == 200
        no_rr_body = no_rr_res.json()
        assert no_rr_body["meta"]["usedAssetRerank"] is False
        assert no_rr_body["meta"]["usedRerank"] is False
        assert no_rr_body["assets"][0]["asset"]["id"] == asset_a_id
        assert no_rr_body["assets"][0]["rerankScore"] is None
        assert len(rerank_requests) == rr_before_skip

        # 5. Multimodal asset rerank failure gracefully falls back to vector order with warning.
        fail_rerank = True
        fb_res = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "冰霜雪原战斗", "mode": "assets", "topK": 5, "useRerank": True},
        )
        assert fb_res.status_code == 200
        fb_body = fb_res.json()
        assert fb_body["meta"]["usedAssetVector"] is True
        assert fb_body["meta"]["usedAssetRerank"] is False
        assert "回退" in (fb_body["meta"]["assetWarning"] or "")
        assert fb_body["assets"][0]["asset"]["id"] == asset_a_id
        fail_rerank = False

    # 6. Verify MCP search_assets supports multimodal Rerank + useRerank toggle!
    mcp_app = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(handler))
    async with mcp_app.router.lifespan_context(mcp_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mcp_app),
            base_url="http://testserver",
        ) as http_client:
            async with streamable_http_client(
                "http://testserver/mcp",
                http_client=http_client,
            ) as (read_stream, write_stream, _):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    res_on = await session.call_tool(
                        "search_assets",
                        {"gameId": game_id, "query": "冰霜雪原战斗", "topK": 5, "useRerank": True},
                    )
                    assert not res_on.isError
                    payload_on = json.loads(res_on.content[0].text)
                    assert payload_on["meta"]["usedRerank"] is True
                    assert payload_on["items"][0]["assetId"] == asset_b_id
                    assert payload_on["items"][0]["rerankScore"] == 0.9

                    res_off = await session.call_tool(
                        "search_assets",
                        {"gameId": game_id, "query": "冰霜雪原战斗", "topK": 5, "useRerank": False},
                    )
                    assert not res_off.isError
                    payload_off = json.loads(res_off.content[0].text)
                    assert payload_off["meta"]["usedRerank"] is False
                    assert payload_off["items"][0]["assetId"] == asset_a_id


def test_vector_space_consistency_guard_for_same_dim_protocol_and_model_switch(
    tmp_path: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        dim = payload.get("dimensions", 8)
        if "messages" in payload:
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.25] * dim}]})
        inputs = payload["input"]
        count = len(inputs) if isinstance(inputs, list) else 1
        return httpx.Response(
            200,
            json={"data": [{"index": i, "embedding": [0.25] * dim} for i in range(count)]},
        )

    app = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        # Start with openai_compatible 8-dim model A.
        client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "openai_compatible",
                    "baseUrl": "https://api.example/v1",
                    "apiKey": "sk-old",
                    "model": "BAAI/bge-m3",
                    "dimensions": 8,
                }
            },
        )
        game = client.post("/api/v1/games", json={"name": "旧库迁移测试"}).json()
        game_id = game["id"]
        assert game["stats"]["indexStatus"] == "ready"
        assert game["stats"]["embeddingProtocol"] == "openai_compatible"

        # Upload a bare image (not indexed under pure-text mode) + a doc (indexed under pure-text).
        img_bytes = _make_png_bytes(width=32, height=32, color=(10, 20, 30, 255))
        up = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[("files", ("bare.png", img_bytes, "image/png"))],
            data={"autoVlm": "false"},
        )
        assert up.status_code == 200
        assert up.json()["vectorSync"] is None

        doc = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("lore.md", "# 序章\n\n星海帝国建立。".encode(), "text/markdown"))],
            data={"category": "worldview"},
        )
        assert _wait_for_job(client, game_id, doc.json()["jobId"])["status"] == "done"

        # Case 1: Switch model with SAME dimension (8) & same protocol -> model mismatch!
        client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "openai_compatible",
                    "baseUrl": "https://api.example/v1",
                    "model": "text-embedding-3-large",
                    "dimensions": 8,
                }
            },
        )
        g_model_mismatch = client.get(f"/api/v1/games/{game_id}").json()
        assert g_model_mismatch["stats"]["indexStatus"] == "dim_mismatch"
        assert g_model_mismatch["stats"]["indexMismatchReason"] == "model"

        # Case 2: Switch to vllm_multimodal with SAME dimension (8) -> protocol mismatch!
        client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "vllm_multimodal",
                    "baseUrl": "http://127.0.0.1:8001",
                    "model": "WeMM-Embedding-9B",
                    "dimensions": 8,
                }
            },
        )
        g_proto_mismatch = client.get(f"/api/v1/games/{game_id}").json()
        assert g_proto_mismatch["stats"]["indexStatus"] == "dim_mismatch"
        assert g_proto_mismatch["stats"]["indexMismatchReason"] == "protocol"

        # Incremental upload must NOT mix vectors into the old table -> returns dim_mismatch!
        img2 = _make_png_bytes(width=32, height=32, color=(99, 88, 77, 255))
        blocked_up = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[("files", ("new_bare.png", img2, "image/png"))],
            data={"autoVlm": "false"},
        )
        assert blocked_up.status_code == 200
        assert blocked_up.json()["vectorSync"]["status"] == "dim_mismatch"

        # mode="assets" returns 409 EMBEDDING_DIM_MISMATCH; mode="lore" degrades cleanly to FTS5.
        assets_409 = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "星海", "mode": "assets"},
        )
        assert assets_409.status_code == 409
        assert assets_409.json()["error"]["code"] == "EMBEDDING_DIM_MISMATCH"

        lore_degraded = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "星海帝国", "mode": "lore"},
        )
        assert lore_degraded.status_code == 200
        assert lore_degraded.json()["meta"]["degradedToFts"] is True
        assert lore_degraded.json()["meta"]["indexMismatchReason"] == "protocol"

        # One-click full reindex rebuilds BOTH chunks_vec AND ALL bare images into assets_vec!
        reindex = client.post(f"/api/v1/games/{game_id}/reindex")
        assert reindex.status_code in (200, 202)
        re_job = _wait_for_job(client, game_id, reindex.json()["jobId"])
        assert re_job["status"] == "done"
        assert re_job["done"] == 3  # 1 chunk + 2 bare images!

        after = client.get(f"/api/v1/games/{game_id}").json()
        assert after["stats"]["indexStatus"] == "ready"
        assert after["stats"]["indexMismatchReason"] is None
        assert after["stats"]["embeddingProtocol"] == "vllm_multimodal"
        assert after["stats"]["embeddingModel"] == "WeMM-Embedding-9B"

        assets_list = client.get(f"/api/v1/games/{game_id}/assets").json()
        assert assets_list["indexedAssetCount"] == 2
        assert assets_list["indexableAssetCount"] == 2
