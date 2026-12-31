"""End-to-end tests for the read-only FastMCP Streamable HTTP server (/mcp)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

from app.config import Settings
from app.main import create_app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_png_bytes(color: tuple[int, int, int, int], size: tuple[int, int] = (640, 480)) -> bytes:
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _semantic_vec(text: str, dim: int = 4) -> list[float]:
    buckets = [
        ("林风眠", "苍穹议会", "决裂", "风衣", "高马尾", "长枪", "立绘"),
        ("赤炎剑", "熔炉", "火焰", "神器", "武器"),
        ("雨夜", "古街", "灯笼", "潜行", "青鸾"),
        ("霜狼", "极光", "冰原", "机甲", "霜刃"),
    ]
    vec = [0.05] * dim
    for idx, keywords in enumerate(buckets):
        slot = idx % dim
        for kw in keywords:
            if kw in text:
                vec[slot] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


class _MockModelUpstream:
    def __init__(self) -> None:
        self.emb_dim = 4
        self.rerank_calls = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8"))

        if path.endswith("/embeddings"):
            raw_input = body["input"]
            texts = raw_input if isinstance(raw_input, list) else [raw_input]
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {
                            "object": "embedding",
                            "index": i,
                            "embedding": _semantic_vec(str(t), dim=self.emb_dim),
                        }
                        for i, t in enumerate(texts)
                    ],
                },
            )

        if path.endswith("/rerank"):
            self.rerank_calls += 1
            docs = body["documents"]
            top_n = int(body.get("top_n", len(docs)))
            scored = [
                {
                    "index": idx,
                    "relevance_score": (
                        0.97 if "决裂" in doc else round(max(0.2, 0.72 - idx * 0.1), 4)
                    ),
                }
                for idx, doc in enumerate(docs)
            ]
            scored.sort(key=lambda item: item["relevance_score"], reverse=True)
            return httpx.Response(200, json={"results": scored[:top_n]})

        return httpx.Response(404, json={"error": {"message": f"unknown path {path}"}})


@contextmanager
def _run_live_server(
    tmp_path: Path,
    *,
    model_transport: httpx.AsyncBaseTransport | None = None,
) -> Iterator[str]:
    """Start a real single-process uvicorn server serving SPA + /api/v1 + /mcp."""
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><body><div id='root'>GameLoreHub Live</div></body></html>",
        encoding="utf-8",
    )

    port = _find_free_port()
    settings = Settings(
        env="production",
        host="127.0.0.1",
        port=port,
        data_dir=tmp_path / "data",
        frontend_dist_dir=dist_dir,
        cors_origins=[],
        log_level="WARNING",
    )
    app = create_app(settings, model_transport=model_transport)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if server.started:
            break
        if not thread.is_alive():
            raise RuntimeError("Live uvicorn test server exited unexpectedly before startup")
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("Timed out waiting for live uvicorn test server")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=8.0)


def _wait_job(client: httpx.Client, game_id: str, job_id: str, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        assert res.status_code == 200, res.text
        status = res.json()["status"]
        if status == "done":
            return
        if status in ("error", "cancelled"):
            raise AssertionError(f"Job {job_id} ended with {status}: {res.json()}")
        time.sleep(0.03)
    raise AssertionError(f"Timed out waiting for job {job_id}")


def _configure_models(
    client: httpx.Client,
    *,
    emb_enabled: bool = True,
    emb_dim: int | None = 4,
    emb_model: str = "mock-emb-4d",
    rerank_enabled: bool = True,
) -> None:
    payload: dict[str, Any] = {
        "embedding": (
            {
                "baseUrl": "https://mock.local/v1",
                "apiKey": "sk-emb",
                "model": emb_model,
                "dimensions": emb_dim,
            }
            if emb_enabled
            else {
                "baseUrl": "",
                "apiKey": "",
                "model": "",
                "dimensions": None,
            }
        ),
        "rerank": {
            "enabled": rerank_enabled,
            "baseUrl": "https://mock.local/v1" if rerank_enabled else "",
            "apiKey": "sk-rerank" if rerank_enabled else "",
            "model": "mock-rerank-v1" if rerank_enabled else "",
        },
    }
    res = client.put("/api/v1/settings/models", json=payload)
    assert res.status_code == 200, res.text


def _seed_two_games(base_url: str) -> dict[str, Any]:
    with httpx.Client(base_url=base_url, timeout=15.0) as client:
        game_a = client.post(
            "/api/v1/games",
            json={
                "name": "星陨物语",
                "slug": "starfall-chronicle",
                "description": "天空圣殿坠落后的东方奇幻流亡史诗",
                "artStyleAnchor": "冷青水墨厚涂，克制光影",
            },
        ).json()
        game_b = client.post(
            "/api/v1/games",
            json={
                "name": "极光纪元",
                "slug": "aurora-era",
                "description": "北境冰原科幻机甲生存世界",
                "artStyleAnchor": "硬朗冷冽科幻写实，冰蓝高光",
            },
        ).json()
        gid_a = game_a["id"]
        gid_b = game_b["id"]

        # Game A entities + relations
        lin = client.post(
            f"/api/v1/games/{gid_a}/entities",
            json={
                "type": "character",
                "name": "林风眠",
                "aliases": ["夜鸦骑士", "断誓者"],
                "faction": "苍穹议会",
                "summary": "原苍穹议会年轻骑士，揭露长老密谋后踏上流亡之路。",
                "personalitySpeech": "语调冷静克制，常用短句确认局势。",
                "visualAnchor": "黑发高马尾，青黑立领风衣配暗金盘扣，手持寒星长枪。",
                "extra": {"武器": "寒星长枪"},
            },
        ).json()
        council = client.post(
            f"/api/v1/games/{gid_a}/entities",
            json={
                "type": "faction",
                "name": "苍穹议会",
                "aliases": ["云海议庭"],
                "summary": "掌管星核与天空圣殿的执政议会。",
                "visualAnchor": "深青素白制式长袍与折翼飞鸟铜徽。",
            },
        ).json()
        shen = client.post(
            f"/api/v1/games/{gid_a}/entities",
            json={
                "type": "character",
                "name": "沈夜",
                "aliases": ["执律官"],
                "faction": "苍穹议会",
                "summary": "议会首席执律官，追捕林风眠。",
                "visualAnchor": "银白短发，猩红内衬披风。",
            },
        ).json()

        client.post(
            f"/api/v1/games/{gid_a}/relations",
            json={
                "sourceEntityId": lin["id"],
                "targetEntityId": council["id"],
                "relationType": "决裂",
                "description": "因揭露星核过载真相而与议会决裂",
                "stage": "第一章",
            },
        )
        client.post(
            f"/api/v1/games/{gid_a}/relations",
            json={
                "sourceEntityId": lin["id"],
                "targetEntityId": shen["id"],
                "relationType": "宿敌",
                "description": "昔日同袍反目追捕",
                "stage": "流亡篇",
            },
        )

        # Game A assets
        lin_up = client.post(
            f"/api/v1/games/{gid_a}/assets/upload",
            files=[
                (
                    "files",
                    ("lin_portrait.png", _make_png_bytes((28, 62, 96, 255)), "image/png"),
                )
            ],
            data={"entityId": lin["id"], "assetRole": "default_portrait", "autoVlm": "false"},
        )
        assert lin_up.status_code == 200, lin_up.text
        lin_asset_id = lin_up.json()["items"][0]["asset"]["id"]
        client.patch(
            f"/api/v1/games/{gid_a}/assets/{lin_asset_id}",
            json={
                "tags": ["高马尾", "风衣", "立绘"],
                "vlmCaption": "冷青水墨风角色立绘，黑发高马尾骑士穿青黑立领风衣手持长枪。",
            },
        )

        alley_up = client.post(
            f"/api/v1/games/{gid_a}/assets/upload",
            files=[("files", ("rain_alley.png", _make_png_bytes((40, 88, 72, 255)), "image/png"))],
            data={"autoVlm": "false"},
        )
        assert alley_up.status_code == 200, alley_up.text
        alley_asset_id = alley_up.json()["items"][0]["asset"]["id"]
        client.patch(
            f"/api/v1/games/{gid_a}/assets/{alley_asset_id}",
            json={
                "tags": ["雨夜", "古街", "灯笼"],
                "vlmCaption": "细雨古街青石板场景参考图，昏黄灯笼倒映在积水中。",
            },
        )

        # Game A documents
        doc_main = client.post(
            f"/api/v1/games/{gid_a}/documents/upload",
            files=[
                (
                    "files",
                    (
                        "main_story.md",
                        (
                            "# 第一章 陨落之夜\n\n## 誓言破碎\n\n"
                            "骑士林风眠察觉苍穹议会长老密谋夺权，在圣殿坠落前夕毅然与议会决裂。"
                        ).encode(),
                        "text/markdown",
                    ),
                )
            ],
            data={"category": "main_story"},
        )
        assert doc_main.status_code == 200, doc_main.text
        _wait_job(client, gid_a, doc_main.json()["jobId"])
        main_doc_id = doc_main.json()["items"][0]["documentId"]
        first_chunk_id = client.get(
            f"/api/v1/games/{gid_a}/documents/{main_doc_id}/chunks"
        ).json()["items"][0]["id"]
        client.patch(
            f"/api/v1/games/{gid_a}/chunks/{first_chunk_id}",
            json={"linkedEntityIds": [lin["id"], council["id"]]},
        )

        doc_side = client.post(
            f"/api/v1/games/{gid_a}/documents/upload",
            files=[
                (
                    "files",
                    (
                        "side_alley.md",
                        (
                            "# 支线 暗巷密信\n\n"
                            "雨夜古街的灯笼下，潜行者交换名为青鸾的密信。"
                        ).encode(),
                        "text/markdown",
                    ),
                )
            ],
            data={"category": "side_quest"},
        )
        assert doc_side.status_code == 200, doc_side.text
        _wait_job(client, gid_a, doc_side.json()["jobId"])

        # Game B completely separate data
        wolf = client.post(
            f"/api/v1/games/{gid_b}/entities",
            json={
                "type": "character",
                "name": "霜狼首领",
                "aliases": ["极光行者"],
                "faction": "北境冰原",
                "summary": "驻守极光冰原的机械义体猎手。",
                "visualAnchor": "白色防寒机甲，冰蓝护目镜，手持霜刃。",
            },
        ).json()
        wolf_up = client.post(
            f"/api/v1/games/{gid_b}/assets/upload",
            files=[
                (
                    "files",
                    (
                        "wolf_mech.png",
                        _make_png_bytes((210, 235, 250, 255), size=(800, 500)),
                        "image/png",
                    ),
                )
            ],
            data={"entityId": wolf["id"], "assetRole": "three_view", "autoVlm": "false"},
        )
        assert wolf_up.status_code == 200, wolf_up.text
        wolf_asset_id = wolf_up.json()["items"][0]["asset"]["id"]
        client.patch(
            f"/api/v1/games/{gid_b}/assets/{wolf_asset_id}",
            json={
                "tags": ["机甲", "冰原", "三视图"],
                "vlmCaption": "极光冰原白色防寒机甲角色三视图，护目镜散发冰蓝微光，手持霜刃。",
            },
        )
        doc_b = client.post(
            f"/api/v1/games/{gid_b}/documents/upload",
            files=[
                (
                    "files",
                    (
                        "aurora.md",
                        (
                            "# 极光纪元\n\n"
                            "北境冰原的霜狼首领在极光爆发夜启动了霜刃防御协议。"
                        ).encode(),
                        "text/markdown",
                    ),
                )
            ],
            data={"category": "worldview"},
        )
        assert doc_b.status_code == 200, doc_b.text
        _wait_job(client, gid_b, doc_b.json()["jobId"])

    return {
        "gid_a": gid_a,
        "gid_b": gid_b,
        "lin": lin,
        "council": council,
        "shen": shen,
        "wolf": wolf,
        "lin_asset_id": lin_asset_id,
        "alley_asset_id": alley_asset_id,
        "wolf_asset_id": wolf_asset_id,
    }


def _parse_json_tool_result(result: types.CallToolResult) -> dict[str, Any]:
    assert result.isError is False, f"Unexpected MCP tool error: {result.content}"
    assert result.content, "Expected non-empty MCP tool content"
    first = result.content[0]
    assert isinstance(first, types.TextContent)
    parsed = json.loads(first.text)
    if result.structuredContent is not None:
        assert result.structuredContent == parsed
    return parsed


def test_real_mcp_client_e2e_two_games_isolation_and_preview(tmp_path: Path) -> None:
    upstream = _MockModelUpstream()

    with _run_live_server(
        tmp_path,
        model_transport=httpx.MockTransport(upstream.handle),
    ) as base_url:
        # 1. Verify single-process hosting of Web UI + REST API + /mcp simultaneously.
        with httpx.Client(base_url=base_url, timeout=10.0) as http_client:
            spa = http_client.get("/")
            assert spa.status_code == 200
            assert "GameLoreHub Live" in spa.text

            health = http_client.get("/api/v1/health")
            assert health.status_code == 200
            health_json = health.json()
            assert health_json["frontendDistReady"] is True
            assert health_json["mcpReady"] is True
            assert health_json["mcpPath"] == "/mcp"

            unknown_mcp = http_client.get("/mcp/unknown")
            assert unknown_mcp.status_code == 404
            assert unknown_mcp.json()["error"]["code"] == "NOT_FOUND"

            _configure_models(http_client, emb_enabled=True, emb_dim=4, rerank_enabled=True)

        seeded = _seed_two_games(base_url)
        gid_a = seeded["gid_a"]
        gid_b = seeded["gid_b"]

        async def _verify_mcp_session() -> None:
            async with streamable_http_client(f"{base_url}/mcp") as (
                read_stream,
                write_stream,
                _get_session_id,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    init_res = await session.initialize()
                    assert init_res.serverInfo.name == "GameLoreHub"

                    # 2. Verify exactly 5 read-only tools are registered.
                    tools_res = await session.list_tools()
                    tool_names = [tool.name for tool in tools_res.tools]
                    assert set(tool_names) == {
                        "list_games",
                        "search_lore",
                        "get_entities",
                        "search_assets",
                        "get_asset_preview",
                    }
                    for tool in tools_res.tools:
                        assert tool.annotations is not None
                        assert tool.annotations.readOnlyHint is True
                        assert tool.annotations.destructiveHint is False

                    # 3. Tool 1: list_games()
                    games_data = _parse_json_tool_result(await session.call_tool("list_games", {}))
                    assert games_data["total"] == 2
                    games_by_id = {g["gameId"]: g for g in games_data["games"]}
                    assert gid_a in games_by_id
                    assert gid_b in games_by_id
                    assert games_by_id[gid_a]["artStyleAnchor"] == "冷青水墨厚涂，克制光影"
                    assert games_by_id[gid_a]["stats"]["entityCount"] == 3
                    assert games_by_id[gid_a]["stats"]["assetCount"] == 2
                    assert games_by_id[gid_b]["stats"]["entityCount"] == 1
                    assert games_by_id[gid_b]["stats"]["assetCount"] == 1

                    # 4. Tool 2: search_lore() with Rerank + category filter + isolation
                    lore_a = _parse_json_tool_result(
                        await session.call_tool(
                            "search_lore",
                            {
                                "gameId": gid_a,
                                "query": "林风眠为什么和苍穹议会决裂",
                                "topK": 5,
                            },
                        )
                    )
                    assert lore_a["total"] >= 1
                    top_chunk = lore_a["items"][0]
                    assert "林风眠" in top_chunk["content"]
                    assert top_chunk["documentTitle"] == "main_story"
                    assert "誓言破碎" in top_chunk["headingPath"]
                    assert seeded["lin"]["id"] in top_chunk["linkedEntityIds"]
                    assert lore_a["meta"]["usedRerank"] is True
                    assert lore_a["meta"]["usedVector"] is True
                    assert lore_a["meta"]["usedFts"] is True
                    assert lore_a["meta"]["embeddingMismatch"] is False

                    # Explicit useRerank=False bypasses global Rerank.
                    lore_no_rr = _parse_json_tool_result(
                        await session.call_tool(
                            "search_lore",
                            {
                                "gameId": gid_a,
                                "query": "林风眠决裂",
                                "useRerank": False,
                            },
                        )
                    )
                    assert lore_no_rr["meta"]["usedRerank"] is False

                    # Category filter restricts to side_quest only.
                    lore_side = _parse_json_tool_result(
                        await session.call_tool(
                            "search_lore",
                            {
                                "gameId": gid_a,
                                "query": "雨夜 古街 青鸾",
                                "category": "side_quest",
                            },
                        )
                    )
                    assert lore_side["total"] == 1
                    assert lore_side["items"][0]["documentCategory"] == "side_quest"

                    # Same Game A query against Game B returns zero Game A content.
                    lore_b = _parse_json_tool_result(
                        await session.call_tool(
                            "search_lore",
                            {
                                "gameId": gid_b,
                                "query": "林风眠为什么和苍穹议会决裂",
                            },
                        )
                    )
                    assert all("林风眠" not in item["content"] for item in lore_b["items"])

                    # 5. Tool 3: get_entities() - query (alias), entityIds (+cross-game missing),
                    #    empty entityIds, and type + limit pagination.
                    ent_alias = _parse_json_tool_result(
                        await session.call_tool(
                            "get_entities",
                            {"gameId": gid_a, "query": "夜鸦骑士"},
                        )
                    )
                    assert ent_alias["total"] >= 1
                    lin_card = ent_alias["items"][0]
                    assert lin_card["entityId"] == seeded["lin"]["id"]
                    assert lin_card["refUri"] == f"gamelore://entity/{seeded['lin']['id']}"
                    assert len(lin_card["relations"]) == 2
                    assert len(lin_card["assets"]) == 1
                    assert lin_card["assets"][0]["assetId"] == seeded["lin_asset_id"]
                    assert (
                        lin_card["assets"][0]["refUri"]
                        == f"gamelore://asset/{seeded['lin_asset_id']}"
                    )
                    assert lin_card["assets"][0]["vlmCaptionSource"] == "manual"
                    assert lin_card["assets"][0]["assetRole"] == "default_portrait"
                    assert (
                        lin_card["assets"][0]["filePath"]
                        == f"/api/v1/games/{gid_a}/assets/{seeded['lin_asset_id']}/file"
                    )

                    ent_ids_res = _parse_json_tool_result(
                        await session.call_tool(
                            "get_entities",
                            {
                                "gameId": gid_a,
                                "entityIds": [seeded["lin"]["id"], seeded["wolf"]["id"]],
                            },
                        )
                    )
                    assert [e["entityId"] for e in ent_ids_res["items"]] == [seeded["lin"]["id"]]
                    assert ent_ids_res["missingEntityIds"] == [seeded["wolf"]["id"]]

                    ent_empty = _parse_json_tool_result(
                        await session.call_tool(
                            "get_entities",
                            {"gameId": gid_a, "entityIds": []},
                        )
                    )
                    assert ent_empty["items"] == []
                    assert ent_empty["total"] == 0

                    ent_limited = _parse_json_tool_result(
                        await session.call_tool(
                            "get_entities",
                            {"gameId": gid_a, "type": "character", "limit": 1},
                        )
                    )
                    assert ent_limited["total"] == 2
                    assert ent_limited["returned"] == 1
                    assert ent_limited["truncated"] is True

                    # 6. Tool 4: search_assets() - vector match, filters, original file download,
                    #    and strict cross-game isolation.
                    assets_a = _parse_json_tool_result(
                        await session.call_tool(
                            "search_assets",
                            {
                                "gameId": gid_a,
                                "query": "黑发高马尾 青黑风衣 长枪 立绘",
                                "topK": 4,
                                "entityId": seeded["lin"]["id"],
                                "assetRole": "default_portrait",
                            },
                        )
                    )
                    assert assets_a["total"] == 1
                    hit_a = assets_a["items"][0]
                    assert hit_a["assetId"] == seeded["lin_asset_id"]
                    assert hit_a["matchMode"] == "vector"
                    assert assets_a["meta"]["usedVector"] is True
                    assert assets_a["meta"]["degradedToLexical"] is False
                    assert (
                        hit_a["filePath"]
                        == f"/api/v1/games/{gid_a}/assets/{seeded['lin_asset_id']}/file"
                    )
                    assert hit_a["entities"][0]["entityId"] == seeded["lin"]["id"]

                    # Cross-game entity filter against Game A returns 0 hits.
                    assets_cross = _parse_json_tool_result(
                        await session.call_tool(
                            "search_assets",
                            {
                                "gameId": gid_a,
                                "query": "冰原 机甲",
                                "entityId": seeded["wolf"]["id"],
                            },
                        )
                    )
                    assert assets_cross["total"] == 0

                    # Game B search returns Game B's own mech reference only.
                    assets_b = _parse_json_tool_result(
                        await session.call_tool(
                            "search_assets",
                            {
                                "gameId": gid_b,
                                "query": "冰原 白色防寒机甲 霜刃",
                            },
                        )
                    )
                    assert assets_b["total"] == 1
                    assert assets_b["items"][0]["assetId"] == seeded["wolf_asset_id"]

                    # 7. Tool 5: get_asset_preview() - WebP ImageContent + metadata + isolation
                    preview_a = await session.call_tool(
                        "get_asset_preview",
                        {"gameId": gid_a, "assetId": seeded["lin_asset_id"]},
                    )
                    assert preview_a.isError is False
                    assert len(preview_a.content) == 2
                    img_block = preview_a.content[0]
                    meta_block = preview_a.content[1]
                    assert isinstance(img_block, types.ImageContent)
                    assert img_block.mimeType == "image/webp"
                    raw_webp = base64.b64decode(img_block.data)
                    with Image.open(io.BytesIO(raw_webp)) as thumb_img:
                        assert thumb_img.format == "WEBP"
                        assert max(thumb_img.size) <= 400

                    assert isinstance(meta_block, types.TextContent)
                    preview_meta = json.loads(meta_block.text)
                    assert preview_meta["gameId"] == gid_a
                    assert preview_meta["assetId"] == seeded["lin_asset_id"]
                    assert (
                        preview_meta["filePath"]
                        == f"/api/v1/games/{gid_a}/assets/{seeded['lin_asset_id']}/file"
                    )
                    assert preview_meta["width"] == 640
                    assert preview_meta["height"] == 480

                    # Cross-game preview request MUST be rejected!
                    cross_preview = await session.call_tool(
                        "get_asset_preview",
                        {"gameId": gid_a, "assetId": seeded["wolf_asset_id"]},
                    )
                    assert cross_preview.isError is True
                    assert isinstance(cross_preview.content[0], types.TextContent)
                    assert "ASSET_NOT_FOUND" in cross_preview.content[0].text

                    # Verify original lossless file path returned by MCP is directly fetchable.
                    async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as dl_client:
                        orig_res = await dl_client.get(preview_meta["filePath"])
                        assert orig_res.status_code == 200
                        assert orig_res.headers["content-type"].startswith("image/png")

                    # Verify trailing-slash /mcp/ also works without redirect errors.
            async with streamable_http_client(f"{base_url}/mcp/") as (
                read_stream_slash,
                write_stream_slash,
                _get_sid_slash,
            ):
                async with ClientSession(read_stream_slash, write_stream_slash) as session2:
                    await session2.initialize()
                    res2 = _parse_json_tool_result(await session2.call_tool("list_games", {}))
                    assert res2["total"] == 2

        asyncio.run(_verify_mcp_session())


def test_mcp_non_silent_degradation_dim_mismatch_and_validation_errors(tmp_path: Path) -> None:
    upstream = _MockModelUpstream()

    with _run_live_server(
        tmp_path,
        model_transport=httpx.MockTransport(upstream.handle),
    ) as base_url:
        # Start with Embedding & Rerank unconfigured.
        with httpx.Client(base_url=base_url, timeout=10.0) as http_client:
            _configure_models(http_client, emb_enabled=False, rerank_enabled=False)

        seeded = _seed_two_games(base_url)
        gid_a = seeded["gid_a"]

        async def _verify_degraded_and_errors() -> None:
            async with streamable_http_client(f"{base_url}/mcp") as (
                read_stream,
                write_stream,
                _get_sid,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()

                    # 1. Unconfigured Embedding: both lore (FTS5) and assets (lexical) degrade
                    #    non-silently, and default useRerank=True does NOT emit spurious warnings.
                    lore_unconf = _parse_json_tool_result(
                        await session.call_tool(
                            "search_lore",
                            {"gameId": gid_a, "query": "林风眠 苍穹议会 决裂"},
                        )
                    )
                    assert lore_unconf["total"] >= 1
                    assert lore_unconf["meta"]["degradedToFts"] is True
                    assert lore_unconf["meta"]["usedRerank"] is False
                    assert lore_unconf["meta"]["warning"]
                    assert "Rerank" not in lore_unconf["meta"]["warning"]

                    assets_unconf = _parse_json_tool_result(
                        await session.call_tool(
                            "search_assets",
                            {"gameId": gid_a, "query": "黑发高马尾 青黑风衣"},
                        )
                    )
                    assert assets_unconf["total"] >= 1
                    assert assets_unconf["items"][0]["assetId"] == seeded["lin_asset_id"]
                    assert assets_unconf["items"][0]["matchMode"] == "lexical"
                    assert assets_unconf["meta"]["degradedToLexical"] is True
                    assert assets_unconf["meta"]["usedVector"] is False
                    assert assets_unconf["meta"]["warning"]

                    # 2. Invalid gameId / path traversal / bad params -> coded MCP ToolError.
                    bad_traversal = await session.call_tool(
                        "search_lore",
                        {"gameId": "../other-game", "query": "林风眠"},
                    )
                    assert bad_traversal.isError is True
                    assert isinstance(bad_traversal.content[0], types.TextContent)
                    assert "INVALID_GAME_ID" in bad_traversal.content[0].text

                    missing_game = await session.call_tool(
                        "get_entities",
                        {"gameId": "00000000-0000-0000-0000-000000000000"},
                    )
                    assert missing_game.isError is True
                    assert isinstance(missing_game.content[0], types.TextContent)
                    assert "GAME_NOT_FOUND" in missing_game.content[0].text

                    bad_category = await session.call_tool(
                        "search_lore",
                        {"gameId": gid_a, "query": "林风眠", "category": "invalid_cat"},
                    )
                    assert bad_category.isError is True
                    assert isinstance(bad_category.content[0], types.TextContent)
                    assert "INVALID_CATEGORY" in bad_category.content[0].text

        asyncio.run(_verify_degraded_and_errors())

        # 3. Build 4D vectors, then switch global config to 8D -> verify explicit dim mismatch!
        with httpx.Client(base_url=base_url, timeout=10.0) as http_client:
            _configure_models(http_client, emb_enabled=True, emb_dim=4, rerank_enabled=False)
            reindex_res = http_client.post(f"/api/v1/games/{gid_a}/reindex")
            assert reindex_res.status_code == 200, reindex_res.text
            _wait_job(http_client, gid_a, reindex_res.json()["jobId"])

            # Verify default useRerank=True when global Rerank is disabled produces ZERO warnings.
            upstream.emb_dim = 4

        async def _verify_ready_no_rerank_warning() -> None:
            async with streamable_http_client(f"{base_url}/mcp") as (
                read_stream,
                write_stream,
                _get_sid,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    lore_ready = _parse_json_tool_result(
                        await session.call_tool(
                            "search_lore",
                            {"gameId": gid_a, "query": "林风眠 决裂"},
                        )
                    )
                    assert lore_ready["meta"]["usedVector"] is True
                    assert lore_ready["meta"]["usedRerank"] is False
                    assert lore_ready["meta"]["warning"] is None

        asyncio.run(_verify_ready_no_rerank_warning())

        with httpx.Client(base_url=base_url, timeout=10.0) as http_client:
            upstream.emb_dim = 8
            _configure_models(
                http_client,
                emb_enabled=True,
                emb_dim=8,
                emb_model="mock-emb-8d",
                rerank_enabled=False,
            )

        async def _verify_dim_mismatch() -> None:
            async with streamable_http_client(f"{base_url}/mcp") as (
                read_stream,
                write_stream,
                _get_sid,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()

                    lore_mm = _parse_json_tool_result(
                        await session.call_tool(
                            "search_lore",
                            {"gameId": gid_a, "query": "林风眠 决裂"},
                        )
                    )
                    assert lore_mm["meta"]["embeddingMismatch"] is True
                    assert lore_mm["meta"]["degradedToFts"] is True
                    assert lore_mm["meta"]["warning"]
                    assert lore_mm["total"] >= 1

                    assets_mm = _parse_json_tool_result(
                        await session.call_tool(
                            "search_assets",
                            {"gameId": gid_a, "query": "黑发高马尾 风衣"},
                        )
                    )
                    assert assets_mm["meta"]["embeddingMismatch"] is True
                    assert assets_mm["meta"]["degradedToLexical"] is True
                    assert assets_mm["meta"]["warning"]
                    assert assets_mm["items"][0]["assetId"] == seeded["lin_asset_id"]
                    assert assets_mm["items"][0]["matchMode"] == "lexical"

        asyncio.run(_verify_dim_mismatch())
