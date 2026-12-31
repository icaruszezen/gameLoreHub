"""Comprehensive regression tests for P0, P1, and P2 audit fixes and scale enhancements."""

from __future__ import annotations

import io
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.db.knowledge_schema import KNOWLEDGE_SCHEMA_VERSION
from app.main import create_app
from app.services.chunking import chunk_sections
from app.services.document_parser import parse_markdown_text


def _make_settings(
    tmp_path: Path,
    *,
    max_assets_per_upload_batch: int = 100,
    max_documents_per_upload_batch: int = 100,
) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "no-dist",
        cors_origins=[],
        max_assets_per_upload_batch=max_assets_per_upload_batch,
        max_documents_per_upload_batch=max_documents_per_upload_batch,
    )


def _create_game(client: TestClient, name: str, slug: str) -> dict[str, Any]:
    res = client.post("/api/v1/games", json={"name": name, "slug": slug})
    assert res.status_code == 201, res.text
    return res.json()


def _make_png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (40, 40)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wait_job(
    client: TestClient,
    game_id: str,
    job_id: str,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        assert res.status_code == 200, res.text
        body = res.json()
        if body["status"] in ("done", "error", "cancelled"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not settle within {timeout}s")


def _make_mock_vlm_and_emb_transport(*, dim: int = 8) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        payload = json.loads(request.content.decode("utf-8"))
        if path.endswith("/embeddings"):
            raw_input = payload.get("input", [])
            items = [raw_input] if isinstance(raw_input, str) else list(raw_input)
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", "mock-emb"),
                    "data": [
                        {
                            "index": i,
                            "embedding": [round(0.1 * (i + 1) + 0.01 * j, 6) for j in range(dim)],
                        }
                        for i in range(len(items))
                    ],
                },
            )
        if path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "model": payload.get("model", "mock-vlm"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    {
                                        "caption": "VLM 自动生成的白雪山巅炼金术士画面描述",
                                        "suggestedTags": ["雪山", "VLM标签"],
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    ],
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(_handler)


# ---------------------------------------------------------------------------
# P0-1: Consistent lexical fallback contract for POST /search mode="assets"
# ---------------------------------------------------------------------------


def test_p0_1_assets_search_degrades_consistently_when_embedding_unconfigured(
    tmp_path: Path,
) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        game_id = _create_game(client, "星穹测试", "star-rail")["id"]

        # Upload an asset with an imported caption (Embedding is NOT configured).
        img_bytes = _make_png_bytes((12, 48, 96))
        upload_res = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[("files", ("silver_blade.png", img_bytes, "image/png"))],
            data={
                "tags": json.dumps(["寒冰", "长剑"]),
                "manifest": json.dumps(
                    [
                        {
                            "vlmCaption": "雪夜石阶上的白发剑士，手持泛蓝长剑",
                            "captionSource": "imported",
                        }
                    ]
                ),
            },
        )
        assert upload_res.status_code == 200, upload_res.text

        # Both mode="all" and mode="assets" must return HTTP 200 with lexical fallback.
        all_res = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "白发剑士", "mode": "all", "topK": 8},
        )
        assets_res = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "白发剑士", "mode": "assets", "topK": 8},
        )
        assert all_res.status_code == 200, all_res.text
        assert assets_res.status_code == 200, assets_res.text

        assets_body = assets_res.json()
        assert len(assets_body["assets"]) == 1
        assert assets_body["assets"][0]["matchMode"] == "lexical"
        assert assets_body["meta"]["usedAssetVector"] is False
        assert assets_body["meta"]["assetsDegradedToLexical"] is True
        assert assets_body["meta"]["warning"]
        assert "Embedding" in assets_body["meta"]["warning"]


# ---------------------------------------------------------------------------
# P0-2: Preserve '/' inside document titles + SHA-256 content deduplication
# ---------------------------------------------------------------------------


def test_p0_2_document_title_slash_preservation_and_sha256_dedupe(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        game_id = _create_game(client, "提瓦特档案", "teyvat")["id"]

        md_a = "# 邀约剧情\n\n阿贝多在龙脊雪山营地回顾实验记录与炼金手记。".encode()
        md_b = "# 角色后日谈\n\n旅行者与同伴在蒙德城酒馆分享旅途见闻与旧日回忆。".encode()
        md_c = "# 绝对路径测试\n\n这段测试用于验证操作系统绝对路径前缀仍会被安全剥离。".encode()

        # First upload: inline '/' titles must NOT be truncated, while OS absolute path is stripped.
        res1 = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[
                ("files", ("阿贝多（邀约/后日谈）.md", md_a, "text/markdown")),
                ("files", ("邀约/后日谈.md", md_b, "text/markdown")),
                ("files", ("/Users/alice/../../docs/世界观总览.md", md_c, "text/markdown")),
            ],
            data={"category": "dialogue"},
        )
        assert res1.status_code == 200, res1.text
        body1 = res1.json()
        assert body1["queuedCount"] == 3
        assert body1["duplicateCount"] == 0
        titles = [item["document"]["title"] for item in body1["items"]]
        assert titles == ["阿贝多（邀约/后日谈）", "邀约/后日谈", "世界观总览"]
        _wait_job(client, game_id, body1["jobId"])

        # Re-uploading identical content (and duplicate inside same batch) must deduplicate.
        md_unique = "# 新章\n\n全新唯一正文内容用于测试同批去重。".encode()
        res2 = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[
                ("files", ("阿贝多（邀约/后日谈）副本.md", md_a, "text/markdown")),
                ("files", ("全新文档.md", md_unique, "text/markdown")),
                ("files", ("全新文档_重复.md", md_unique, "text/markdown")),
            ],
            data={"category": "dialogue"},
        )
        assert res2.status_code == 200, res2.text
        body2 = res2.json()
        assert body2["queuedCount"] == 1
        assert body2["duplicateCount"] == 2
        assert body2["items"][0]["status"] == "duplicate"
        assert body2["items"][0]["duplicate"] is True
        assert body2["items"][0]["documentId"] == body1["items"][0]["documentId"]
        assert body2["items"][1]["status"] == "queued"
        assert body2["items"][2]["status"] == "duplicate"
        assert body2["items"][2]["documentId"] == body2["items"][1]["documentId"]
        _wait_job(client, game_id, body2["jobId"])

        docs = client.get(f"/api/v1/games/{game_id}/documents").json()
        assert docs["totalAll"] == 4  # 3 original + 1 unique new

        # Download header with '/' in filename must still succeed cleanly.
        raw_res = client.get(
            f"/api/v1/games/{game_id}/documents/{body1['items'][0]['documentId']}/raw"
        )
        assert raw_res.status_code == 200


# ---------------------------------------------------------------------------
# P0-3: YAML Frontmatter, Setext '---' guard, and dead relative link cleanup
# ---------------------------------------------------------------------------


def test_p0_3_markdown_frontmatter_setext_guard_and_dead_links(tmp_path: Path) -> None:
    asset_uuid = "11111111-1111-4111-8111-111111111111"
    entity_uuid = "22222222-2222-4222-8222-222222222222"
    md = f"""---
title: 雪山炼金手记
folder: 剧情/蒙德/雪山
tags:
  - 炼金术
  - 蒙德
---

# 营地记录

**记录人**：阿贝多
---

这是一段完整的自然段落，后面紧跟水平分隔线，绝对不应该被误判成二级标题。
---

参见 [西风骑士团](./factions/knights.md) 与 [[蒙德城|自由之都]]，
死图 ![旧立绘](../images/dead.png) 与 ![[old_embed.png]] 应被清理；
保留外部链接 [官网](https://example.com/lore) 与站内协议：
![立绘](gamelore://asset/{asset_uuid}) 和 [阿贝多](gamelore://entity/{entity_uuid})。

```markdown
[保留代码块内相对链接](./keep-in-code.md)
```
"""

    parsed = parse_markdown_text(md)
    assert parsed.frontmatter["title"] == "雪山炼金手记"
    assert parsed.frontmatter["folder"] == "剧情/蒙德/雪山"
    assert parsed.frontmatter["tags"] == ["炼金术", "蒙德"]

    # Frontmatter must NOT leak into any chunk or section text.
    all_text = "\n".join(s.text for s in parsed.sections)
    all_headings = [s.heading_path for s in parsed.sections]
    assert "tags:" not in all_text
    assert "雪山炼金手记" not in all_text

    # Neither "**记录人**：阿贝多" nor the prose sentence may become a Setext H2 heading!
    assert all("记录人" not in h for h in all_headings)
    assert all("完整" not in h for h in all_headings)

    # Dead relative links/images cleaned; https, code block, and gamelore:// preserved.
    assert "./factions/knights.md" not in all_text
    assert "西风骑士团" in all_text
    assert "自由之都" in all_text
    assert "../images/dead.png" not in all_text
    assert "old_embed.png" not in all_text
    assert "https://example.com/lore" in all_text
    assert f"gamelore://asset/{asset_uuid}" in all_text
    assert f"gamelore://entity/{entity_uuid}" in all_text
    assert "./keep-in-code.md" in all_text

    # End-to-end ingest also backfills folderPath from YAML frontmatter.
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        game_id = _create_game(client, "雪山测试", "snow-test")["id"]
        up = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("albedo.md", md.encode("utf-8"), "text/markdown"))],
            data={"category": "worldview"},
        )
        assert up.status_code == 200, up.text
        _wait_job(client, game_id, up.json()["jobId"])
        doc_id = up.json()["items"][0]["documentId"]
        detail = client.get(f"/api/v1/games/{game_id}/documents/{doc_id}").json()
        assert detail["folderPath"] == "剧情/蒙德/雪山"


# ---------------------------------------------------------------------------
# P1: Short sibling chunk merging + PATCH linkedEntityIds isManualEdited guard
# ---------------------------------------------------------------------------


def test_p1_short_sibling_merging_and_chunk_link_edit_protection(tmp_path: Path) -> None:
    lines = ["# 角色语音合集", "", "## 战斗语音"]
    for i in range(1, 11):
        lines.extend([f"### 语音 {i}", f"第 {i} 条简短战斗语音台词，释放元素爆发！", ""])
    lines.extend(["## 闲聊语音", "### 天气台词", "今天的风儿甚是喧嚣，适合去高处观景。", ""])
    md = "\n".join(lines)

    parsed = parse_markdown_text(md)
    merged_chunks = chunk_sections(parsed.sections, chunk_size=600, chunk_overlap=80)
    unmerged_chunks = chunk_sections(
        parsed.sections,
        chunk_size=600,
        chunk_overlap=80,
        min_chunk_size=0,
    )
    # 10 short siblings under "## 战斗语音" merge while staying separate from "## 闲聊语音".
    assert len(unmerged_chunks) == 11
    assert len(merged_chunks) <= 3
    assert any("战斗语音" in c.heading_path for c in merged_chunks)
    assert any("闲聊语音" in c.heading_path for c in merged_chunks)
    assert not any(
        ("战斗语音" in c.content and "闲聊语音" in c.content) for c in merged_chunks
    )

    # API test: PATCH /chunks/{id} updating ONLY linkedEntityIds must NOT set isManualEdited=True.
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        game_id = _create_game(client, "切片保护测试", "chunk-guard")["id"]
        ent = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "温迪"},
        ).json()
        up = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("voice.md", md.encode("utf-8"), "text/markdown"))],
            data={"category": "dialogue"},
        )
        _wait_job(client, game_id, up.json()["jobId"])
        doc_id = up.json()["items"][0]["documentId"]
        chunks = client.get(f"/api/v1/games/{game_id}/documents/{doc_id}/chunks").json()["items"]
        first_chunk = chunks[0]
        assert first_chunk["isManualEdited"] is False

        # Patch ONLY linkedEntityIds -> isManualEdited stays False!
        patch_link = client.patch(
            f"/api/v1/games/{game_id}/chunks/{first_chunk['id']}",
            json={"linkedEntityIds": [ent["id"]]},
        )
        assert patch_link.status_code == 200, patch_link.text
        assert patch_link.json()["isManualEdited"] is False
        assert patch_link.json()["linkedEntityIds"] == [ent["id"]]

        # Reparse with overwriteManual=false succeeds because no chunk was manually edited.
        reparse_ok = client.post(
            f"/api/v1/games/{game_id}/documents/{doc_id}/reparse",
            json={"overwriteManual": False},
        )
        assert reparse_ok.status_code == 200, reparse_ok.text
        _wait_job(client, game_id, reparse_ok.json()["jobId"])

        # Now edit content -> isManualEdited becomes True, and stays True after a link-only patch.
        new_chunk = client.get(f"/api/v1/games/{game_id}/documents/{doc_id}/chunks").json()[
            "items"
        ][0]
        patch_content = client.patch(
            f"/api/v1/games/{game_id}/chunks/{new_chunk['id']}",
            json={"content": new_chunk["content"] + "\n人工补充台词注释。"},
        )
        assert patch_content.status_code == 200
        assert patch_content.json()["isManualEdited"] is True

        patch_link_after = client.patch(
            f"/api/v1/games/{game_id}/chunks/{new_chunk['id']}",
            json={"linkedEntityIds": [ent["id"]]},
        )
        assert patch_link_after.status_code == 200
        assert patch_link_after.json()["isManualEdited"] is True


# ---------------------------------------------------------------------------
# P1: Batch upsert entities/relations, GET /relations, pagination & folders
# ---------------------------------------------------------------------------


def test_p1_batch_upsert_entities_relations_pagination_and_folders(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        game_id = _create_game(client, "批量规模测试", "scale-test")["id"]

        # Batch upsert 4 entities with folder hierarchies.
        batch_res = client.post(
            f"/api/v1/games/{game_id}/entities/batch-upsert",
            json={
                "items": [
                    {
                        "type": "character",
                        "name": "琴",
                        "folderPath": "角色/蒙德",
                        "aliases": ["代理团长"],
                        "faction": "西风骑士团",
                        "extra": {"weapon": "单手剑"},
                    },
                    {
                        "type": "character",
                        "name": "芭芭拉",
                        "folderPath": "角色/蒙德",
                        "faction": "西风教会",
                    },
                    {
                        "type": "character",
                        "name": "钟离",
                        "folderPath": "角色/璃月",
                        "faction": "往生堂",
                    },
                    {
                        "type": "faction",
                        "name": "西风骑士团",
                        "folderPath": "势力",
                    },
                ]
            },
        )
        assert batch_res.status_code == 200, batch_res.text
        batch_body = batch_res.json()
        assert batch_body["createdCount"] == 4
        assert batch_body["updatedCount"] == 0
        jean_id = batch_body["items"][0]["entity"]["id"]
        assert batch_body["items"][0]["entity"]["refUri"] == f"gamelore://entity/{jean_id}"

        # Re-run batch upsert with mergeAliases=True & mergeExtra=True + one unchanged item.
        batch_res2 = client.post(
            f"/api/v1/games/{game_id}/entities/batch-upsert",
            json={
                "mergeAliases": True,
                "mergeExtra": True,
                "items": [
                    {
                        "type": "character",
                        "name": "琴",
                        "aliases": ["蒲公英骑士"],
                        "extra": {"vision": "风"},
                    },
                    {
                        "type": "character",
                        "name": "钟离",
                        "folderPath": "角色/璃月",
                        "faction": "往生堂",
                    },
                ],
            },
        )
        assert batch_res2.status_code == 200, batch_res2.text
        body2 = batch_res2.json()
        assert body2["createdCount"] == 0
        assert body2["updatedCount"] == 1
        assert body2["unchangedCount"] == 1
        updated_jean = body2["items"][0]["entity"]
        assert updated_jean["id"] == jean_id
        assert set(updated_jean["aliases"]) == {"代理团长", "蒲公英骑士"}
        assert updated_jean["extra"] == {"weapon": "单手剑", "vision": "风"}
        assert updated_jean["folderPath"] == "角色/蒙德"

        # Folder hierarchy + pagination on GET /entities.
        page1 = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"folderPath": "角色", "recursive": "true", "page": 1, "pageSize": 2},
        ).json()
        assert page1["total"] == 3
        assert page1["totalAll"] == 4
        assert len(page1["items"]) == 2
        assert page1["page"] == 1
        assert page1["pageSize"] == 2
        assert len(page1["folders"]) == 2  # 势力, 角色

        exact_root_roles = client.get(
            f"/api/v1/games/{game_id}/entities",
            params={"folderPath": "角色", "recursive": "false"},
        ).json()
        assert exact_root_roles["total"] == 0

        # Batch upsert relations by name AND UUID, with skipInvalid=True.
        rel_res = client.post(
            f"/api/v1/games/{game_id}/relations/batch-upsert",
            json={
                "skipInvalid": True,
                "items": [
                    {
                        "sourceName": "琴",
                        "targetName": "芭芭拉",
                        "relationType": "姐妹",
                        "description": "亲生姐妹",
                        "stage": "全篇",
                    },
                    {
                        "sourceEntityId": jean_id,
                        "targetName": "西风骑士团",
                        "targetType": "faction",
                        "relationType": "代理团长",
                    },
                    {
                        "sourceName": "不存在的角色",
                        "targetName": "琴",
                        "relationType": "宿敌",
                    },
                ],
            },
        )
        assert rel_res.status_code == 200, rel_res.text
        rel_body = rel_res.json()
        assert rel_body["createdCount"] == 2
        assert rel_body["failedCount"] == 1

        # Re-run with updated description -> 1 updated, 1 unchanged.
        rel_res2 = client.post(
            f"/api/v1/games/{game_id}/relations/batch-upsert",
            json={
                "items": [
                    {
                        "sourceName": "琴",
                        "targetName": "芭芭拉",
                        "relationType": "姐妹",
                        "description": "蒙德古恩希尔德家族姐妹",
                        "stage": "全篇",
                    },
                    {
                        "sourceEntityId": jean_id,
                        "targetName": "西风骑士团",
                        "targetType": "faction",
                        "relationType": "代理团长",
                    },
                ]
            },
        )
        assert rel_res2.status_code == 200, rel_res2.text
        assert rel_res2.json()["updatedCount"] == 1
        assert rel_res2.json()["unchangedCount"] == 1

        # GET /relations with filters & pagination.
        rels_list = client.get(
            f"/api/v1/games/{game_id}/relations",
            params={"entityId": jean_id, "relationType": "姐妹", "page": 1, "pageSize": 10},
        ).json()
        assert rels_list["total"] == 1
        assert rels_list["totalAll"] == 2
        assert set(rels_list["relationTypes"]) == {"姐妹", "代理团长"}
        assert rels_list["items"][0]["description"] == "蒙德古恩希尔德家族姐妹"


# ---------------------------------------------------------------------------
# P1 + P2: Asset per-file manifest, batch cap, vlmCaptionSource protection
# ---------------------------------------------------------------------------


def test_p1_p2_asset_manifest_batch_limit_and_vlm_caption_protection(tmp_path: Path) -> None:
    transport = _make_mock_vlm_and_emb_transport(dim=8)
    app = create_app(
        _make_settings(tmp_path, max_assets_per_upload_batch=3),
        model_transport=transport,
    )
    with TestClient(app) as client:
        # Configure VLM + Embedding models.
        cfg_res = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "baseUrl": "https://mock.local/v1",
                    "apiKey": "k-emb",
                    "model": "mock-emb",
                    "dimensions": 8,
                },
                "vlm": {
                    "baseUrl": "https://mock.local/v1",
                    "apiKey": "k-vlm",
                    "model": "mock-vlm",
                    "concurrency": 2,
                },
            },
        )
        assert cfg_res.status_code == 200, cfg_res.text

        game_id = _create_game(client, "素材清单测试", "manifest-test")["id"]
        e1 = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "优菈"},
        ).json()
        e2 = client.post(
            f"/api/v1/games/{game_id}/entities",
            json={"type": "character", "name": "安柏"},
        ).json()

        img1 = _make_png_bytes((20, 80, 160))
        img2 = _make_png_bytes((180, 40, 40))
        img3 = _make_png_bytes((40, 160, 80))
        img4 = _make_png_bytes((120, 120, 40))

        # Exceeding max_assets_per_upload_batch (3) returns HTTP 400 TOO_MANY_FILES.
        too_many = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[
                ("files", ("1.png", img1, "image/png")),
                ("files", ("2.png", img2, "image/png")),
                ("files", ("3.png", img3, "image/png")),
                ("files", ("4.png", img4, "image/png")),
            ],
        )
        assert too_many.status_code == 400
        assert too_many.json()["error"]["code"] == "TOO_MANY_FILES"

        # Single batch upload with per-file manifest (dict keyed by filename) + autoVlm=True.
        manifest = {
            "eula.png": {
                "entityId": e1["id"],
                "assetRole": "default_portrait",
                "tags": ["立绘", "浪花骑士"],
                "vlmCaption": "外部导入的优菈立绘描述",
                "captionSource": "imported",
                "setAsEntityCover": True,
            },
            "amber.png": {
                "bindings": [
                    {"entityId": e2["id"], "assetRole": "default_portrait", "note": "侦察骑士"}
                ],
                "tags": ["立绘", "兔兔伯爵"],
            },
        }
        up_res = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[
                ("files", ("eula.png", img1, "image/png")),
                ("files", ("amber.png", img2, "image/png")),
            ],
            data={"manifest": json.dumps(manifest), "autoVlm": "true"},
        )
        assert up_res.status_code == 200, up_res.text
        up_body = up_res.json()
        assert up_body["createdCount"] == 2
        eula_asset = up_body["items"][0]["asset"]
        amber_asset = up_body["items"][1]["asset"]

        # Imported caption was preserved and NOT enqueued into auto-VLM; Amber WAS enqueued.
        assert eula_asset["vlmCaption"] == "外部导入的优菈立绘描述"
        assert eula_asset["vlmCaptionSource"] == "imported"
        assert eula_asset["refUri"] == f"gamelore://asset/{eula_asset['id']}"
        assert up_body["vlmJobId"] is not None
        assert up_body["vlmJob"]["total"] == 1
        _wait_job(client, game_id, up_body["vlmJobId"])

        # Verify setAsEntityCover took effect.
        e1_detail = client.get(f"/api/v1/games/{game_id}/entities/{e1['id']}").json()
        assert e1_detail["coverAssetId"] == eula_asset["id"]

        # Verify Amber received VLM caption with source='vlm'.
        amber_after = client.get(f"/api/v1/games/{game_id}/assets/{amber_asset['id']}").json()
        assert amber_after["vlmCaptionSource"] == "vlm"
        assert amber_after["vlmStatus"] == "done"

        # Manually edit Amber's caption -> source becomes 'manual'.
        manual_patch = client.patch(
            f"/api/v1/games/{game_id}/assets/{amber_asset['id']}",
            json={"vlmCaption": "人工精修后的安柏定稿描述"},
        )
        assert manual_patch.status_code == 200
        assert manual_patch.json()["vlmCaptionSource"] == "manual"

        # vlm-batch with force=False skips both 'imported' (eula) and 'manual' (amber).
        skip_res = client.post(
            f"/api/v1/games/{game_id}/assets/vlm-batch",
            json={"assetIds": [eula_asset["id"], amber_asset["id"]], "force": False},
        )
        assert skip_res.status_code == 200
        assert skip_res.json()["queuedCount"] == 0
        assert skip_res.json()["skippedProtectedCount"] == 2

        # force=True, overwriteManual=False refreshes 'imported' while protecting 'manual'.
        force_res = client.post(
            f"/api/v1/games/{game_id}/assets/vlm-batch",
            json={
                "assetIds": [eula_asset["id"], amber_asset["id"]],
                "force": True,
                "overwriteManual": False,
            },
        )
        assert force_res.status_code == 200
        assert force_res.json()["queuedAssetIds"] == [eula_asset["id"]]
        assert force_res.json()["skippedProtectedCount"] == 1
        _wait_job(client, game_id, force_res.json()["jobId"])

        amber_protected = client.get(f"/api/v1/games/{game_id}/assets/{amber_asset['id']}").json()
        assert amber_protected["vlmCaption"] == "人工精修后的安柏定稿描述"
        assert amber_protected["vlmCaptionSource"] == "manual"

        # vlm-batch with force=True, overwriteManual=True explicitly overwrites 'manual'.
        force_manual_res = client.post(
            f"/api/v1/games/{game_id}/assets/vlm-batch",
            json={
                "assetIds": [amber_asset["id"]],
                "force": True,
                "overwriteManual": True,
            },
        )
        assert force_manual_res.status_code == 200
        assert force_manual_res.json()["queuedAssetIds"] == [amber_asset["id"]]
        _wait_job(client, game_id, force_manual_res.json()["jobId"])
        amber_overwritten = client.get(
            f"/api/v1/games/{game_id}/assets/{amber_asset['id']}"
        ).json()
        assert amber_overwritten["vlmCaptionSource"] == "vlm"
        assert "VLM 自动生成" in amber_overwritten["vlmCaption"]


# ---------------------------------------------------------------------------
# P2: Document q scope hint, gamelore:// reference protocol, v1 DB migration
# ---------------------------------------------------------------------------


def test_p2_doc_scope_hint_gamelore_references_and_v1_migration(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        game_a = _create_game(client, "游戏A", "game-a")["id"]
        game_b = _create_game(client, "游戏B", "game-b")["id"]

        # Create entities & asset in Game A, plus an entity in Game B for isolation check.
        ent_a = client.post(
            f"/api/v1/games/{game_a}/entities",
            json={"type": "character", "name": "荧"},
        ).json()
        ent_b = client.post(
            f"/api/v1/games/{game_b}/entities",
            json={"type": "character", "name": "跨游戏角色"},
        ).json()
        asset_a = client.post(
            f"/api/v1/games/{game_a}/assets/upload",
            files=[("files", ("lumine.png", _make_png_bytes((220, 200, 90)), "image/png"))],
        ).json()["items"][0]["asset"]

        # Upload Markdown in Game A referencing in-game asset + entity AND cross-game entity.
        lore_md = (
            f"# 序章\n\n"
            f"主角 [荧](gamelore://entity/{ent_a['id']}) 站在悬崖边，"
            f"跨库引用 [禁区](gamelore://entity/{ent_b['id']}) 不可被误关联。\n\n"
            f"![定妆图](gamelore://asset/{asset_a['id']})\n"
        )
        up = client.post(
            f"/api/v1/games/{game_a}/documents/upload",
            files=[("files", ("prologue.md", lore_md.encode("utf-8"), "text/markdown"))],
            data={"category": "main_story", "folderPath": "主线/序章"},
        )
        assert up.status_code == 200, up.text
        _wait_job(client, game_a, up.json()["jobId"])
        doc_a = up.json()["items"][0]["documentId"]

        # GET /documents?q= exposes explicit metadata-only scope hint.
        doc_search = client.get(
            f"/api/v1/games/{game_a}/documents",
            params={"q": "悬崖边"},
        ).json()
        assert doc_search["total"] == 0
        assert doc_search["searchScope"] == ["title", "sourceFilename", "folderPath"]
        assert doc_search["searchHint"]
        assert "POST /api/v1/games/" in doc_search["searchHint"]

        # Auto-linked entity IDs strictly include Game A's entity and exclude Game B's entity.
        chunks = client.get(f"/api/v1/games/{game_a}/documents/{doc_a}/chunks").json()["items"]
        assert len(chunks) == 1
        assert chunks[0]["linkedEntityIds"] == [ent_a["id"]]
        assert chunks[0]["referencedAssetIds"] == [asset_a["id"]]

        # POST /search returns referencedAssetIds on lore hits.
        search_res = client.post(
            f"/api/v1/games/{game_a}/search",
            json={"query": "悬崖边", "mode": "lore"},
        ).json()
        assert len(search_res["lore"]) == 1
        assert search_res["lore"][0]["referencedAssetIds"] == [asset_a["id"]]

        # POST /references/resolve resolves Game A's URIs and rejects Game B's URI as missing.
        resolve_res = client.post(
            f"/api/v1/games/{game_a}/references/resolve",
            json={
                "uris": [
                    f"gamelore://asset/{asset_a['id']}",
                    f"gamelore://entity/{ent_a['id']}",
                    f"gamelore://document/{doc_a}",
                    f"gamelore://entity/{ent_b['id']}",
                ]
            },
        )
        assert resolve_res.status_code == 200, resolve_res.text
        resolved = resolve_res.json()
        assert len(resolved["assets"]) == 1
        assert resolved["assets"][0]["assetId"] == asset_a["id"]
        assert len(resolved["entities"]) == 1
        assert resolved["entities"][0]["entityId"] == ent_a["id"]
        assert len(resolved["documents"]) == 1
        assert resolved["documents"][0]["documentId"] == doc_a
        assert resolved["missingUris"] == [f"gamelore://entity/{ent_b['id']}"]

    # Legacy v1 SQLite auto-migration check on fresh app boot.
    legacy_dir = tmp_path / "legacy"
    app_legacy = create_app(_make_settings(legacy_dir))
    with TestClient(app_legacy) as client:
        gid = _create_game(client, "旧库迁移", "legacy-v1")["id"]
    db_path = legacy_dir / "data" / "games" / gid / "knowledge.db"
    conn = sqlite3.connect(db_path)
    try:
        # Simulate a v1 DB missing folder_path, content_sha256, vlm_caption_source.
        conn.executescript(
            """
            PRAGMA foreign_keys = OFF;
            DROP TABLE assets;
            DROP TABLE documents;
            DROP TABLE entities;
            CREATE TABLE entities (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                name TEXT NOT NULL,
                aliases_json TEXT NOT NULL DEFAULT '[]',
                faction TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                personality_speech TEXT NOT NULL DEFAULT '',
                visual_anchor TEXT NOT NULL DEFAULT '',
                extra_json TEXT NOT NULL DEFAULT '{}',
                cover_asset_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE documents (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'other',
                source_filename TEXT NOT NULL,
                source_format TEXT NOT NULL,
                raw_path TEXT NOT NULL,
                file_size INTEGER NOT NULL DEFAULT 0,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE assets (
                id TEXT PRIMARY KEY,
                original_name TEXT NOT NULL,
                storage_name TEXT NOT NULL,
                thumb_name TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                file_size INTEGER NOT NULL DEFAULT 0,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT NOT NULL UNIQUE,
                tags_json TEXT NOT NULL DEFAULT '[]',
                vlm_caption TEXT NOT NULL DEFAULT '',
                vlm_status TEXT NOT NULL DEFAULT 'none',
                vlm_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO assets (
                id, original_name, storage_name, thumb_name, mime_type,
                file_size, width, height, sha256, tags_json,
                vlm_caption, vlm_status, vlm_error, created_at, updated_at
            ) VALUES (
                '33333333-3333-4333-8333-333333333333', 'old.png', 'old.png', 'old.webp',
                'image/png', 100, 10, 10, 'abc123', '[]',
                '旧库手工填写的描述', 'none', NULL,
                '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            );
            UPDATE meta SET value = '1' WHERE key = 'schema_version';
            PRAGMA foreign_keys = ON;
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Re-open app: auto-migration upgrades v1 -> v2 and backfills vlm_caption_source='manual'.
    app_migrated = create_app(_make_settings(legacy_dir))
    with TestClient(app_migrated) as client:
        asset_detail = client.get(
            f"/api/v1/games/{gid}/assets/33333333-3333-4333-8333-333333333333"
        )
        assert asset_detail.status_code == 200, asset_detail.text
        assert asset_detail.json()["vlmCaptionSource"] == "manual"

    conn = sqlite3.connect(db_path)
    try:
        ver = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
        assert ver == KNOWLEDGE_SCHEMA_VERSION
    finally:
        conn.close()
