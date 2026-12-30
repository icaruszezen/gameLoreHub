#!/usr/bin/env python3
"""Live end-to-end verification for single-process GameLoreHub (Web UI + REST API + /mcp).

Run via `make verify-mcp` (from repo root) or:
    cd backend && uv run python ../scripts/verify_mcp.py
    cd backend && uv run python ../scripts/verify_mcp.py --url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
FRONTEND_INDEX = ROOT_DIR / "frontend" / "dist" / "index.html"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_sample_png(color: tuple[int, int, int, int], size: tuple[int, int]) -> bytes:
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _parse_json_result(result: types.CallToolResult, label: str) -> dict[str, Any]:
    if result.isError:
        raise AssertionError(f"{label} returned MCP tool error: {result.content}")
    if not result.content or not isinstance(result.content[0], types.TextContent):
        raise AssertionError(f"{label} returned unexpected content: {result.content}")
    return json.loads(result.content[0].text)


async def _wait_job(client: httpx.AsyncClient, game_id: str, job_id: str) -> None:
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        res = await client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        res.raise_for_status()
        body = res.json()
        if body["status"] == "done":
            return
        if body["status"] in ("error", "cancelled"):
            raise AssertionError(f"Background job {job_id} failed: {body}")
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for job {job_id}")


async def _run_e2e_checks(base_url: str) -> None:
    created_game_ids: list[str] = []
    async with httpx.AsyncClient(base_url=base_url, timeout=20.0) as http_client:
        # 1. Verify Web UI (SPA), REST /api/v1/health, and /mcp/unknown -> 404.
        spa_res = await http_client.get("/")
        if spa_res.status_code != 200 or "<html" not in spa_res.text.lower():
            raise AssertionError(
                f"Expected built frontend SPA HTML at /, got {spa_res.status_code}"
            )
        print("[ok] Web UI (/) served production SPA HTML")

        health_res = await http_client.get("/api/v1/health")
        health_res.raise_for_status()
        health = health_res.json()
        if not health.get("frontendDistReady") or not health.get("mcpReady"):
            raise AssertionError(f"Unexpected health payload: {health}")
        print(
            f"[ok] REST /api/v1/health -> v{health['version']} "
            f"(env={health['environment']}, mcp={health['mcpPath']})"
        )

        unknown_mcp = await http_client.get("/mcp/unknown")
        if unknown_mcp.status_code != 404:
            raise AssertionError(f"Expected 404 for /mcp/unknown, got {unknown_mcp.status_code}")

        try:
            # 2. Seed 2 completely isolated test games through REST API.
            suffix = str(int(time.time()))[-6:]
            game_a = (
                await http_client.post(
                    "/api/v1/games",
                    json={
                        "name": f"MCP验收游戏A-星陨物语-{suffix}",
                        "description": "东方奇幻世界观验收样本",
                        "artStyleAnchor": "冷青水墨厚涂，克制自然光影",
                    },
                )
            ).json()
            gid_a = game_a["id"]
            created_game_ids.append(gid_a)

            game_b = (
                await http_client.post(
                    "/api/v1/games",
                    json={
                        "name": f"MCP验收游戏B-极光纪元-{suffix}",
                        "description": "极地科幻机甲验收样本",
                        "artStyleAnchor": "冷冽硬核科幻写实，冰蓝金属高光",
                    },
                )
            ).json()
            gid_b = game_b["id"]
            created_game_ids.append(gid_b)

            lin = (
                await http_client.post(
                    f"/api/v1/games/{gid_a}/entities",
                    json={
                        "type": "character",
                        "name": "林风眠",
                        "aliases": ["夜鸦骑士"],
                        "faction": "苍穹议会",
                        "summary": "原苍穹议会骑士，因揭露长老密谋而与议会决裂。",
                        "personalitySpeech": "冷静克制，言简意赅。",
                        "visualAnchor": "黑发高马尾，青黑立领风衣，手持寒星长枪。",
                    },
                )
            ).json()
            council = (
                await http_client.post(
                    f"/api/v1/games/{gid_a}/entities",
                    json={
                        "type": "faction",
                        "name": "苍穹议会",
                        "summary": "掌管星核的天空执政议会。",
                        "visualAnchor": "深青与素白制式长袍。",
                    },
                )
            ).json()
            await http_client.post(
                f"/api/v1/games/{gid_a}/relations",
                json={
                    "sourceEntityId": lin["id"],
                    "targetEntityId": council["id"],
                    "relationType": "决裂",
                    "description": "揭露星核过载真相后彻底决裂",
                    "stage": "第一章",
                },
            )
            lin_up = (
                await http_client.post(
                    f"/api/v1/games/{gid_a}/assets/upload",
                    files=[
                        (
                            "files",
                            (
                                "lin_portrait.png",
                                _make_sample_png((30, 64, 96, 255), (640, 480)),
                                "image/png",
                            ),
                        )
                    ],
                    data={
                        "entityId": lin["id"],
                        "assetRole": "default_portrait",
                        "autoVlm": "false",
                    },
                )
            ).json()
            lin_asset_id = lin_up["items"][0]["asset"]["id"]
            await http_client.patch(
                f"/api/v1/games/{gid_a}/assets/{lin_asset_id}",
                json={
                    "tags": ["高马尾", "青黑风衣", "立绘"],
                    "vlmCaption": "冷青水墨风格角色立绘，黑发高马尾骑士身穿青黑风衣手持长枪。",
                },
            )
            doc_a = (
                await http_client.post(
                    f"/api/v1/games/{gid_a}/documents/upload",
                    files=[
                        (
                            "files",
                            (
                                "starfall_ch1.md",
                                (
                                    "# 第一章 陨落之夜\n\n## 誓言破碎\n\n"
                                    "骑士林风眠察觉苍穹议会长老密谋夺权，"
                                    "在天空圣殿坠落前夕毅然决裂。"
                                ).encode(),
                                "text/markdown",
                            ),
                        )
                    ],
                    data={"category": "main_story"},
                )
            ).json()
            await _wait_job(http_client, gid_a, doc_a["jobId"])

            wolf = (
                await http_client.post(
                    f"/api/v1/games/{gid_b}/entities",
                    json={
                        "type": "character",
                        "name": "霜狼首领",
                        "aliases": ["极光行者"],
                        "faction": "北境冰原",
                        "summary": "驻守北境极光冰原的机械猎手。",
                        "visualAnchor": "白色防寒机甲，冰蓝护目镜，手持霜刃。",
                    },
                )
            ).json()
            wolf_up = (
                await http_client.post(
                    f"/api/v1/games/{gid_b}/assets/upload",
                    files=[
                        (
                            "files",
                            (
                                "wolf_three_view.png",
                                _make_sample_png((200, 232, 248, 255), (800, 500)),
                                "image/png",
                            ),
                        )
                    ],
                    data={
                        "entityId": wolf["id"],
                        "assetRole": "three_view",
                        "autoVlm": "false",
                    },
                )
            ).json()
            wolf_asset_id = wolf_up["items"][0]["asset"]["id"]
            await http_client.patch(
                f"/api/v1/games/{gid_b}/assets/{wolf_asset_id}",
                json={
                    "tags": ["机甲", "冰原", "三视图"],
                    "vlmCaption": "极光冰原白色防寒机甲三视图，冰蓝护目镜搭配霜刃武器。",
                },
            )
            doc_b = (
                await http_client.post(
                    f"/api/v1/games/{gid_b}/documents/upload",
                    files=[
                        (
                            "files",
                            (
                                "aurora_lore.md",
                                (
                                    "# 极光纪元\n\n"
                                    "北境冰原的霜狼首领在极光夜启动了霜刃防御协议。"
                                ).encode(),
                                "text/markdown",
                            ),
                        )
                    ],
                    data={"category": "worldview"},
                )
            ).json()
            await _wait_job(http_client, gid_b, doc_b["jobId"])
            print(f"[ok] Seeded 2 isolated test games: A={gid_a}, B={gid_b}")

            # 3. Connect with real official MCP Streamable HTTP client and verify all 5 tools.
            mcp_url = f"{base_url.rstrip('/')}/mcp"
            async with streamable_http_client(mcp_url) as (
                read_stream,
                write_stream,
                _get_session_id,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    init_result = await session.initialize()
                    print(
                        f"[ok] MCP initialized: server={init_result.serverInfo.name} "
                        f"protocol={init_result.protocolVersion}"
                    )

                    tools_result = await session.list_tools()
                    tool_names = sorted(t.name for t in tools_result.tools)
                    expected_tools = sorted(
                        [
                            "list_games",
                            "search_lore",
                            "get_entities",
                            "search_assets",
                            "get_asset_preview",
                        ]
                    )
                    if tool_names != expected_tools:
                        raise AssertionError(
                            f"Tool list mismatch: got {tool_names}, expected {expected_tools}"
                        )
                    print(f"[ok] MCP tools/list verified: {', '.join(tool_names)}")

                    # Tool 1: list_games
                    games_res = _parse_json_result(
                        await session.call_tool("list_games", {}), "list_games"
                    )
                    found_ids = {g["gameId"] for g in games_res["games"]}
                    if gid_a not in found_ids or gid_b not in found_ids:
                        raise AssertionError("list_games missing one or both test games")
                    print(f"[ok] list_games() returned {games_res['total']} games")

                    # Tool 2: search_lore + cross-game isolation
                    lore_a = _parse_json_result(
                        await session.call_tool(
                            "search_lore",
                            {"gameId": gid_a, "query": "林风眠 苍穹议会 决裂", "topK": 5},
                        ),
                        "search_lore(A)",
                    )
                    if lore_a["total"] < 1 or "林风眠" not in lore_a["items"][0]["content"]:
                        raise AssertionError(
                            f"search_lore(A) failed to match expected chunk: {lore_a}"
                        )

                    lore_b_cross = _parse_json_result(
                        await session.call_tool(
                            "search_lore",
                            {"gameId": gid_b, "query": "林风眠 苍穹议会 决裂", "topK": 5},
                        ),
                        "search_lore(B cross)",
                    )
                    if any("林风眠" in item["content"] for item in lore_b_cross["items"]):
                        raise AssertionError("Cross-game lore leakage detected in Game B!")
                    print(
                        "[ok] search_lore() hit Game A chunk and confirmed zero leakage in Game B"
                    )

                    # Tool 3: get_entities + alias + cross-game missingEntityIds
                    ent_a = _parse_json_result(
                        await session.call_tool(
                            "get_entities",
                            {"gameId": gid_a, "query": "夜鸦骑士"},
                        ),
                        "get_entities(A alias)",
                    )
                    if not ent_a["items"] or ent_a["items"][0]["entityId"] != lin["id"]:
                        raise AssertionError(f"get_entities alias lookup failed: {ent_a}")
                    if not ent_a["items"][0]["relations"] or not ent_a["items"][0]["assets"]:
                        raise AssertionError("get_entities missing relations or bound assets")

                    ent_cross = _parse_json_result(
                        await session.call_tool(
                            "get_entities",
                            {"gameId": gid_a, "entityIds": [lin["id"], wolf["id"]]},
                        ),
                        "get_entities(cross)",
                    )
                    if ent_cross["missingEntityIds"] != [wolf["id"]]:
                        raise AssertionError(
                            f"Expected foreign entity in missingEntityIds, got {ent_cross}"
                        )
                    print(
                        "[ok] get_entities() returned full card/relations/assets "
                        "with strict isolation"
                    )

                    # Tool 4: search_assets + original file fetch + isolation
                    assets_a = _parse_json_result(
                        await session.call_tool(
                            "search_assets",
                            {
                                "gameId": gid_a,
                                "query": "黑发高马尾 青黑风衣 立绘",
                                "entityId": lin["id"],
                                "assetRole": "default_portrait",
                            },
                        ),
                        "search_assets(A)",
                    )
                    if not assets_a["items"] or assets_a["items"][0]["assetId"] != lin_asset_id:
                        raise AssertionError(f"search_assets(A) failed: {assets_a}")

                    assets_b = _parse_json_result(
                        await session.call_tool(
                            "search_assets",
                            {"gameId": gid_b, "query": "极光 冰原 白色防寒机甲"},
                        ),
                        "search_assets(B)",
                    )
                    if not assets_b["items"] or assets_b["items"][0]["assetId"] != wolf_asset_id:
                        raise AssertionError(f"search_assets(B) failed: {assets_b}")

                    orig_dl = await http_client.get(assets_a["items"][0]["filePath"])
                    orig_dl.raise_for_status()
                    match_mode = assets_a["items"][0]["matchMode"]
                    print(
                        f"[ok] search_assets() matched Game A ({match_mode}) "
                        "& Game B and verified original file download"
                    )

                    # Tool 5: get_asset_preview + WebP validation + cross-game rejection
                    preview_res = await session.call_tool(
                        "get_asset_preview",
                        {"gameId": gid_a, "assetId": lin_asset_id},
                    )
                    if preview_res.isError or len(preview_res.content) < 2:
                        raise AssertionError(f"get_asset_preview failed: {preview_res}")
                    img_block = preview_res.content[0]
                    is_webp = (
                        isinstance(img_block, types.ImageContent)
                        and img_block.mimeType == "image/webp"
                    )
                    if not is_webp:
                        raise AssertionError(
                            f"Expected image/webp ImageContent, got {img_block}"
                        )
                    webp_bytes = base64.b64decode(img_block.data)
                    with Image.open(io.BytesIO(webp_bytes)) as img:
                        if img.format != "WEBP" or max(img.size) > 400:
                            raise AssertionError(
                                f"Invalid WebP thumbnail: format={img.format}, size={img.size}"
                            )
                        thumb_size = img.size

                    cross_preview = await session.call_tool(
                        "get_asset_preview",
                        {"gameId": gid_a, "assetId": wolf_asset_id},
                    )
                    if not cross_preview.isError:
                        raise AssertionError("Cross-game get_asset_preview must fail!")
                    print(
                        f"[ok] get_asset_preview() decoded WebP {thumb_size[0]}x{thumb_size[1]} "
                        "and rejected cross-game assetId"
                    )
        finally:
            for gid in created_game_ids:
                try:
                    await http_client.delete(f"/api/v1/games/{gid}")
                except Exception as exc:
                    print(f"[warn] Failed to clean up test game {gid}: {exc}", file=sys.stderr)


def _terminate_proc(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
    except ProcessLookupError:
        return


def _run_with_temporary_server() -> None:
    if not FRONTEND_INDEX.is_file():
        raise SystemExit(
            "[verify-mcp] frontend/dist/index.html not found. Run `make build` first."
        )

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="gamelorehub-verify-mcp-") as tmp_dir:
        env = os.environ.copy()
        env["GAMELORE_ENV"] = "production"
        env["GAMELORE_HOST"] = "127.0.0.1"
        env["GAMELORE_PORT"] = str(port)
        env["GAMELORE_DATA_DIR"] = str(Path(tmp_dir) / "data")
        env["GAMELORE_LOG_LEVEL"] = "WARNING"

        popen_kwargs: dict[str, object] = {"env": env}
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(
            [sys.executable, "-m", "app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=BACKEND_DIR,
            **popen_kwargs,
        )
        try:
            deadline = time.monotonic() + 15.0
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"Single-process server exited prematurely with code {proc.returncode}"
                    )
                try:
                    res = httpx.get(f"{base_url}/api/v1/health", timeout=1.0)
                    if res.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            if not ready:
                raise RuntimeError("Timed out waiting for temporary single-process server")

            print(f"[verify-mcp] Started isolated single-process server at {base_url}")
            asyncio.run(_run_e2e_checks(base_url))
        finally:
            _terminate_proc(proc)
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="End-to-end verification of single-process GameLoreHub with a real MCP client."
    )
    parser.add_argument(
        "--url",
        default=None,
        help="Verify against an already running server (e.g. http://127.0.0.1:8000). "
        "When omitted, launches a temporary isolated single-process production server.",
    )
    args = parser.parse_args()

    if args.url:
        print(f"[verify-mcp] Targeting running server at {args.url}")
        asyncio.run(_run_e2e_checks(args.url.rstrip("/")))
    else:
        _run_with_temporary_server()

    print("[verify-mcp] ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
