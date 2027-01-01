"""Comprehensive regression tests covering all P0, P1, and P2 container audit fixes."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image, ImageStat

from app import __version__
from app.config import Settings
from app.main import create_app
from app.mcp.server import is_allowed_mcp_host, is_allowed_mcp_origin
from app.services.chunking import chunk_sections
from app.services.document_parser import parse_markdown_text
from app.services.image_processing import (
    prepare_image_for_multimodal,
    process_image_bytes,
)
from app.services.text_segmentation import (
    build_chunk_index_text,
    build_fts_match_queries,
    extract_search_terms,
    segment_text_for_fts,
)


def _make_settings(
    tmp_path: Path,
    *,
    env: str = "test",
    access_token: str = "",
    mcp_allowed_hosts: list[str] | None = None,
    mcp_allowed_origins: list[str] | None = None,
) -> Settings:
    return Settings(
        env=env,  # type: ignore[arg-type]
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "frontend_dist",
        access_token=access_token,
        mcp_allowed_hosts=mcp_allowed_hosts or [],
        mcp_allowed_origins=mcp_allowed_origins or [],
    )


def _make_png(color: tuple[int, int, int], size: tuple[int, int] = (48, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_fadein_gif() -> bytes:
    """Create a 5-frame GIF whose frame 0 is blank white and frame 2 has sharp contrast."""
    blank = Image.new("RGB", (64, 64), (250, 250, 250))
    vivid = Image.new("RGB", (64, 64), (20, 30, 40))
    for y in range(16, 48):
        for x in range(16, 48):
            vivid.putpixel((x, y), (240, 60, 40) if (x + y) % 2 == 0 else (20, 210, 240))
    frames = [blank, blank, vivid, vivid, blank]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=100)
    return buf.getvalue()


def _wait_job(
    client: TestClient,
    game_id: str,
    job_id: str,
    timeout: float = 15.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] in ("done", "error", "cancelled"):
            return body
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} timed out")


# ---------------------------------------------------------------------------
# P0-1: Cross-origin API Key Exfiltration & Redirect Blocking
# ---------------------------------------------------------------------------


def test_p0_1_model_probe_and_settings_block_cross_origin_key_exfiltration(tmp_path: Path) -> None:
    seen_requests: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((str(request.url), request.headers.get("authorization")))
        if str(request.url).startswith("https://redirect.example"):
            return httpx.Response(
                302,
                headers={"Location": "https://evil-target.example/steal"},
            )
        return httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]}]},
        )

    app = create_app(_make_settings(tmp_path), probe_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        # 1. Save real Embedding API key for trusted host.
        save_res = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "openai_compatible",
                    "baseUrl": "https://trusted.internal:8001/v1",
                    "apiKey": "sk-super-secret-key-9999",
                    "model": "embed-v1",
                    "dimensions": 4,
                }
            },
        )
        assert save_res.status_code == 200
        assert save_res.json()["embedding"]["hasApiKey"] is True

        # 2. Same-origin probe omitting apiKey MAY reuse stored key.
        same_probe = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {
                    "baseUrl": "https://trusted.internal:8001/v1",
                    "model": "embed-v1",
                },
            },
        )
        assert same_probe.status_code == 200
        assert same_probe.json()["ok"] is True
        assert seen_requests[-1][1] == "Bearer sk-super-secret-key-9999"

        # 3. Cross-origin probe omitting apiKey MUST NOT forward stored secret!
        evil_probe = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {
                    "baseUrl": "https://attacker.example/capture",
                    "model": "embed-v1",
                },
            },
        )
        assert evil_probe.status_code == 200
        assert seen_requests[-1][0].startswith("https://attacker.example/capture")
        assert seen_requests[-1][1] is None

        # 4. Redirect responses MUST NOT be followed.
        redir_before = len(seen_requests)
        redir_probe = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {
                    "baseUrl": "https://redirect.example/v1",
                    "model": "embed-v1",
                },
            },
        )
        assert redir_probe.status_code == 200
        assert redir_probe.json()["ok"] is False
        assert len(seen_requests) == redir_before + 1

        # 5. PUT /settings/models changing baseUrl origin without apiKey MUST clear old secret.
        changed_origin = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "openai_compatible",
                    "baseUrl": "https://new-host.example/v1",
                    "model": "embed-v1",
                    "dimensions": 4,
                }
            },
        )
        assert changed_origin.status_code == 200
        assert changed_origin.json()["embedding"]["hasApiKey"] is False
        assert changed_origin.json()["embedding"]["apiKeyMasked"] == ""


# ---------------------------------------------------------------------------
# P0-2: MCP Host/Origin Guard, Security Headers, Optional GAMELORE_ACCESS_TOKEN
# ---------------------------------------------------------------------------


def test_p0_2_mcp_host_origin_guard_security_headers_and_optional_token(tmp_path: Path) -> None:
    # Unit checks for LAN + custom allowlist helpers
    assert is_allowed_mcp_host("127.0.0.1:17001") is True
    assert is_allowed_mcp_host("localhost:8000") is True
    assert is_allowed_mcp_host("192.168.50.47:17001") is True
    assert is_allowed_mcp_host("10.0.0.5:8000") is True
    assert is_allowed_mcp_host("gamelorehub:8000") is True
    assert is_allowed_mcp_host("evil-attacker.example:17001") is False
    assert is_allowed_mcp_host(
        "lore.myteam.example:443",
        allowed_hosts=["lore.myteam.example"],
    ) is True

    assert is_allowed_mcp_origin("https://evil-attacker.example") is False
    assert is_allowed_mcp_origin("http://192.168.50.47:17001") is True
    assert is_allowed_mcp_origin(
        "https://lore.myteam.example",
        allowed_origins=["https://lore.myteam.example"],
    ) is True

    app = create_app(
        _make_settings(
            tmp_path,
            env="production",
            access_token="secret-audit-token-42",
            mcp_allowed_hosts=["custom.internal"],
            mcp_allowed_origins=["https://custom.internal"],
        )
    )
    with TestClient(app) as client:
        # Health stays accessible without token and carries baseline security headers.
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.headers.get("x-content-type-options") == "nosniff"
        assert health.headers.get("x-frame-options") == "SAMEORIGIN"
        assert health.headers.get("referrer-policy") == "no-referrer"

        # Protected REST endpoints reject missing/wrong token with 401.
        unauth = client.get("/api/v1/games")
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

        ok_bearer = client.get(
            "/api/v1/games",
            headers={"Authorization": "Bearer secret-audit-token-42"},
        )
        assert ok_bearer.status_code == 200

        ok_apikey = client.get(
            "/api/v1/games",
            headers={"X-API-Key": "secret-audit-token-42"},
        )
        assert ok_apikey.status_code == 200

        # /mcp rejects unauthenticated calls, forged Host, and forged Origin.
        mcp_body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "sec-test", "version": "1.0"},
            },
        }
        mcp_headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer secret-audit-token-42",
        }
        assert client.post("/mcp", json=mcp_body).status_code == 401

        forged_host = client.post(
            "/mcp",
            json=mcp_body,
            headers={**mcp_headers, "Host": "evil-attacker.example:17001"},
        )
        assert forged_host.status_code == 403
        assert forged_host.json()["error"]["code"] == "INVALID_HOST"

        forged_origin = client.post(
            "/mcp",
            json=mcp_body,
            headers={**mcp_headers, "Origin": "https://evil-attacker.example"},
        )
        assert forged_origin.status_code == 403
        assert forged_origin.json()["error"]["code"] == "INVALID_ORIGIN"

        valid_lan = client.post(
            "/mcp",
            json=mcp_body,
            headers={
                **mcp_headers,
                "Host": "192.168.50.47:17001",
                "Origin": "http://192.168.50.47:17001",
            },
        )
        assert valid_lan.status_code == 200


# ---------------------------------------------------------------------------
# P1-1: Legacy Document SHA-256 Migration Backfill & Dedupe
# ---------------------------------------------------------------------------


def test_p1_1_legacy_document_sha256_backfilled_on_migration_and_dedupes(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app1 = create_app(settings)
    raw_md = b"# Legacy Doc\n\nSome lore content for SHA-256 migration verification.\n"
    expected_sha = hashlib.sha256(raw_md).hexdigest()

    with TestClient(app1) as client:
        gid = client.post("/api/v1/games", json={"name": "迁移测试"}).json()["id"]
        up = client.post(
            f"/api/v1/games/{gid}/documents/upload",
            files=[("files", ("legacy.md", raw_md, "text/markdown"))],
            data={"category": "worldview"},
        )
        assert up.status_code == 200
        doc_id = up.json()["items"][0]["documentId"]
        _wait_job(client, gid, up.json()["jobId"])

    # Simulate pre-v3 migrated DB where content_sha256 is empty and schema_version is '2'.
    db_path = tmp_path / "data" / "games" / gid / "knowledge.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE documents SET content_sha256 = '' WHERE id = ?", (doc_id,))
    conn.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    # Re-open app -> ensure_migrated MUST backfill content_sha256 automatically.
    app2 = create_app(settings)
    with TestClient(app2) as client:
        detail = client.get(f"/api/v1/games/{gid}/documents/{doc_id}")
        assert detail.status_code == 200
        assert detail.json()["contentSha256"] == expected_sha

        # Re-uploading the exact same file MUST deduplicate cleanly!
        dup = client.post(
            f"/api/v1/games/{gid}/documents/upload",
            files=[("files", ("legacy_copy.md", raw_md, "text/markdown"))],
            data={"category": "worldview"},
        )
        assert dup.status_code == 200
        assert dup.json()["duplicateCount"] == 1
        assert dup.json()["queuedCount"] == 0


# ---------------------------------------------------------------------------
# P1-2, P1-3, P1-4, P1-6, P1-7: Multimodal Rerank (topK>16 no truncation,
# entity_aliases preserved, mmCache reuse & cleanup, concurrency cap,
# entity negative filtering & ranking, MCP get_entities maxAssetsPerEntity)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_p1_multimodal_rerank_cache_aliases_topk_entity_scoring_and_mcp(
    tmp_path: Path,
) -> None:
    rerank_payloads: list[dict[str, Any]] = []
    rerank_inflight = 0
    max_rerank_inflight = 0
    low_rerank_mode = False

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal rerank_inflight, max_rerank_inflight
        url = str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        if url.endswith("/embeddings"):
            # Deterministic 4D unit vector based on payload length/hash
            seed = sum(ord(ch) for ch in json.dumps(body, sort_keys=True)[:120]) % 100
            v = [0.6, 0.5 + (seed % 10) * 0.01, 0.4, 0.3]
            norm = sum(x * x for x in v) ** 0.5
            vec = [x / norm for x in v]
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": vec}]})

        if url.endswith("/rerank"):
            rerank_inflight += 1
            max_rerank_inflight = max(max_rerank_inflight, rerank_inflight)
            rerank_payloads.append(body)
            await asyncio.sleep(0.02)
            rerank_inflight -= 1
            docs = body["documents"]
            top_n = body.get("top_n", len(docs))
            if low_rerank_mode:
                res = [{"index": i, "relevance_score": 0.01} for i in range(min(top_n, len(docs)))]
            else:
                res = [
                    {"index": i, "relevance_score": round(0.95 - i * 0.02, 4)}
                    for i in range(min(top_n, len(docs)))
                ]
            return httpx.Response(200, json={"results": res})

        return httpx.Response(404, json={"message": f"unexpected {url}"})

    app = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(handler))

    with TestClient(app) as client:
        cfg = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "protocol": "vllm_multimodal",
                    "baseUrl": "http://127.0.0.1:8001",
                    "apiKey": "sk-local",
                    "model": "WeMM-Embedding-9B",
                    "dimensions": 4,
                    "concurrency": 4,
                },
                "rerank": {
                    "enabled": True,
                    "protocol": "vllm_multimodal",
                    "baseUrl": "http://127.0.0.1:8002",
                    "apiKey": "sk-local",
                    "model": "Qwen3-VL-Reranker-8B",
                    "concurrency": 2,
                },
            },
        )
        assert cfg.status_code == 200
        assert cfg.json()["rerank"]["concurrency"] == 2

        gid = client.post("/api/v1/games", json={"name": "终末地测试"}).json()["id"]

        # Create entities for alias & ranking tests
        zhuang = client.post(
            f"/api/v1/games/{gid}/entities",
            json={
                "type": "character",
                "name": "庄方宜",
                "aliases": ["ZhuangFangyi", "阿庄"],
                "faction": "宏山科学院",
                "summary": "武陵城重要人物。",
            },
        ).json()
        tang = client.post(
            f"/api/v1/games/{gid}/entities",
            json={
                "type": "character",
                "name": "汤汤",
                "aliases": ["Tangtang"],
                "faction": "清波寨",
                "summary": "清波寨与武陵相关角色，涉及清波寨与息壤故事。",
                "visualAnchor": "清波寨武陵息壤服饰风格",
                "personalitySpeech": "清波寨口吻谈论武陵与息壤",
                "extra": {"note": "清波寨 武陵 息壤"},
            },
        ).json()

        # Upload 20 distinct PNG assets bound to 庄方宜 (tests topK=20 > max_rerank=16 & mmCache)
        files = [
            (
                "files",
                (f"art_{i:02d}.png", _make_png((i * 11 % 255, (i * 37) % 255, 100)), "image/png"),
            )
            for i in range(20)
        ]
        up_a = client.post(
            f"/api/v1/games/{gid}/assets/upload",
            files=files,
            data={"entityId": zhuang["id"], "assetRole": "default_portrait", "tags": "立绘"},
        )
        assert up_a.status_code == 200
        assert up_a.json()["createdCount"] == 20
        asset_ids = [it["asset"]["id"] for it in up_a.json()["items"]]

        # Verify mmCache files were persisted during multimodal embedding!
        mm_cache_dir = tmp_path / "data" / "games" / gid / "mmCache"
        assert mm_cache_dir.is_dir()
        assert len(list(mm_cache_dir.glob("*.jpg"))) == 20

        # P1-2 & P1-3: topK=20 with multimodal Rerank MUST NOT truncate to 16 AND MUST pass aliases!
        rerank_payloads.clear()
        sr_20 = client.post(
            f"/api/v1/games/{gid}/search",
            json={"query": "ZhuangFangyi 立绘", "mode": "assets", "topK": 20, "useRerank": True},
        )
        assert sr_20.status_code == 200
        body_20 = sr_20.json()
        assert len(body_20["assets"]) == 20
        assert body_20["meta"]["usedAssetRerank"] is True
        # First 16 reranked, remaining 4 appended with rerankScore=None
        assert body_20["assets"][0]["rerankScore"] is not None
        assert body_20["assets"][16]["rerankScore"] is None
        # Verify entity alias 'ZhuangFangyi' was included in the multimodal Rerank text!
        mm_doc_texts = [
            part["text"]
            for doc in rerank_payloads[-1]["documents"]
            if isinstance(doc, dict)
            for part in doc["content"]
            if part.get("type") == "text"
        ]
        assert any("ZhuangFangyi" in t for t in mm_doc_texts)

        # P1-4a: Explicitly named entity (庄方宜) MUST outrank secondary multi-field entity (汤汤),
        # and scores MUST NOT saturate at 1.0!
        ent_rank = client.post(
            f"/api/v1/games/{gid}/search",
            json={"query": "武陵 息壤 庄方宜 清波寨", "mode": "entities", "topK": 5},
        ).json()
        names = [h["entity"]["name"] for h in ent_rank["entities"]]
        assert names.index("庄方宜") < names.index("汤汤")
        assert all(h["score"] < 1.0 for h in ent_rank["entities"])

        # P1-4b: Out-of-domain query with low Rerank scores (<0.12) MUST NOT pollute entities!
        low_rerank_mode = True
        neg_all = client.post(
            f"/api/v1/games/{gid}/search",
            json={
                "query": "量子力学超导托卡马克核聚变反应堆",
                "mode": "all",
                "topK": 5,
                "useRerank": True,
            },
        ).json()
        assert neg_all["entities"] == []
        low_rerank_mode = False

        # P1-7: Deleting an asset MUST also remove its mmCache JPEG file!
        del_aid = asset_ids[-1]
        assert (mm_cache_dir / f"{del_aid}.jpg").is_file()
        del_res = client.delete(f"/api/v1/games/{gid}/assets/{del_aid}")
        assert del_res.status_code == 200
        assert not (mm_cache_dir / f"{del_aid}.jpg").exists()

    # P1-6 & P1-7: Verify MCP get_entities default maxAssetsPerEntity=6, assetsTruncated,
    # serverInfo.version, AND real concurrent Rerank semaphore capping at concurrency=2!
    app_mcp = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(handler))
    async with app_mcp.router.lifespan_context(app_mcp):
        transport = httpx.ASGITransport(app=app_mcp)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as hc:
            # Fire 6 concurrent asset Rerank searches -> in-flight count MUST stay <= 2!
            conc_res = await asyncio.gather(
                *(
                    hc.post(
                        f"/api/v1/games/{gid}/search",
                        json={
                            "query": "庄方宜 立绘",
                            "mode": "assets",
                            "topK": 6,
                            "useRerank": True,
                        },
                    )
                    for _ in range(6)
                )
            )
            assert all(r.status_code == 200 for r in conc_res)
            assert 1 <= max_rerank_inflight <= 2

            async with streamable_http_client("http://testserver/mcp", http_client=hc) as (r, w, _):
                async with ClientSession(r, w) as session:
                    init_res = await session.initialize()
                    assert init_res.serverInfo.version == __version__

                    res_default = await session.call_tool(
                        "get_entities",
                        {"gameId": gid, "entityIds": [zhuang["id"]]},
                    )
                    assert not res_default.isError
                    ent_payload = json.loads(res_default.content[0].text)
                    item = ent_payload["items"][0]
                    assert item["assetCount"] == 19
                    assert len(item["assets"]) == 6
                    assert item["assetsTruncated"] is True

                    res_zero = await session.call_tool(
                        "get_entities",
                        {
                            "gameId": gid,
                            "entityIds": [tang["id"]],
                            "maxAssetsPerEntity": 0,
                            "includeExtra": False,
                        },
                    )
                    assert not res_zero.isError
                    tang_item = json.loads(res_zero.content[0].text)["items"][0]
                    assert tang_item["assets"] == []
                    assert tang_item["extra"] == {}


# ---------------------------------------------------------------------------
# P1-5: Animated GIF Smart Keyframe Selection
# ---------------------------------------------------------------------------


def test_p1_5_animated_gif_skips_blank_fadein_frame0(tmp_path: Path) -> None:
    gif_bytes = _make_fadein_gif()
    processed = process_image_bytes(gif_bytes, thumb_max_edge=400)
    with Image.open(io.BytesIO(processed.thumb_bytes)) as thumb_im:
        thumb_std = ImageStat.Stat(thumb_im.convert("L")).stddev[0]
    assert thumb_std > 30.0  # Blank white frame 0 would have stddev == 0!

    gif_path = tmp_path / "fade.gif"
    gif_path.write_bytes(gif_bytes)
    mm_jpeg = prepare_image_for_multimodal(gif_path)
    with Image.open(io.BytesIO(mm_jpeg)) as mm_im:
        mm_std = ImageStat.Stat(mm_im.convert("L")).stddev[0]
    assert mm_std > 30.0


# ---------------------------------------------------------------------------
# P2-3 & P2-4: Per-Game Lexicon, Document Title in Index Text, Nav Footer & Banner Cleaning
# ---------------------------------------------------------------------------


def test_p2_3_and_p2_4_lexicon_doc_title_nav_footer_and_metadata_banner() -> None:
    # 1. Per-game lexicon preserves shattered CJK proper nouns intact (including '的' in 祀的画)
    # and preserves real term frequency so BM25 ranks lore-dense chunks above brief mentions.
    lex = ("终末地工业", "艾维文娜", "祀的画", "终末地", "弭弗", "岁兽")
    seg = segment_text_for_fts(
        "终末地工业在祀的画中记录了艾维文娜、弭弗与岁兽。终末地工业再次提及终末地工业。",
        extra_terms=lex,
    )
    seg_tokens = seg.split()
    for term in lex:
        assert term in seg_tokens
    assert seg_tokens.count("终末地工业") == 3

    terms = extract_search_terms("祀的画 弭弗 艾维文娜", extra_terms=lex)
    assert "祀的画" in terms
    assert "弭弗" in terms
    assert "艾维文娜" in terms
    and_q, _, _ = build_fts_match_queries("祀的画", extra_terms=lex)
    assert and_q == '"祀的画"'

    # 2. build_chunk_index_text prepends document_title when absent from heading_path.
    composed = build_chunk_index_text(
        "进程·复苏",
        "正文内容",
        document_title="主线·序章｜02 进程·复苏",
    )
    assert composed.startswith("主线·序章｜02 进程·复苏 / 进程·复苏\n正文内容")

    # 3. Markdown parser strips standalone wiki nav footers.
    md = (
        "# 进程·冷启动\n\n"
        "**所属章节**：序章 | **上线版本**：1.0 | **任务 ID**：`e0m0`\n\n"
        "## 剧情概要\n\n"
        "管理员从沉睡中醒来，与佩丽卡重逢。\n\n"
        "← 上一篇：静候光临 | [返回进程导读](./index.md) | 下一篇：进程·复苏 →\n"
    )
    parsed = parse_markdown_text(md)
    assert "上一篇" not in parsed.normalized_text
    assert "下一篇" not in parsed.normalized_text

    # 4. Leading metadata-only H1 banner folds into its immediate child section cleanly.
    drafts = chunk_sections(parsed.sections, chunk_size=600, chunk_overlap=80, min_chunk_size=120)
    assert len(drafts) == 1
    assert "**所属章节**：序章" in drafts[0].content
    assert "管理员从沉睡中醒来" in drafts[0].content
    assert drafts[0].heading_path == "进程·冷启动 / 剧情概要"
