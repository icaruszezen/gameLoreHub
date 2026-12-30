"""Tests for Chinese FTS5 + sqlite-vec RRF hybrid RAG, Rerank, chunk CRUD, reparse, and reindex."""

from __future__ import annotations

import io
import json
import math
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.services.text_segmentation import build_fts_match_queries, segment_text_for_fts


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def _create_game(client: TestClient, name: str) -> dict[str, Any]:
    res = client.post("/api/v1/games", json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()


def _create_entity(client: TestClient, game_id: str, name: str) -> dict[str, Any]:
    res = client.post(
        f"/api/v1/games/{game_id}/entities",
        json={"type": "character", "name": name},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _make_image_bytes(color: tuple[int, int, int, int] = (20, 40, 220, 255)) -> bytes:
    img = Image.new("RGBA", (320, 240), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wait_for_job(
    client: TestClient,
    game_id: str,
    job_id: str,
    *,
    timeout: float = 8.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/games/{game_id}/jobs/{job_id}")
        assert res.status_code == 200, res.text
        last = res.json()
        if last["status"] in ("done", "error", "cancelled"):
            return last
        time.sleep(0.03)
    raise AssertionError(f"Timed out waiting for job {job_id}: {last}")


def _configure_models(
    client: TestClient,
    *,
    emb_enabled: bool = True,
    emb_dim: int | None = 4,
    emb_model: str = "mock-emb-4d",
    rerank_enabled: bool = False,
    rerank_base_url: str = "https://mock.local/v1",
    rerank_model: str = "mock-rerank-v1",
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
            "baseUrl": rerank_base_url,
            "apiKey": "sk-rerank" if rerank_base_url else "",
            "model": rerank_model,
        },
    }
    res = client.put("/api/v1/settings/models", json=payload)
    assert res.status_code == 200, res.text


def _lore_vector(text: str, dim: int = 4) -> list[float]:
    """Deterministic semantic buckets supporting synonym recall without exact keyword overlap."""
    buckets = [
        ("背叛", "决裂", "倒戈", "反目", "誓言破碎", "密谋夺权", "内讧", "林风眠"),
        ("星核", "天空圣殿", "坠落", "灾变", "纪元", "苍穹议会", "古代遗迹"),
        ("赤炎剑", "锻造", "铁匠", "熔炉", "神器", "武器", "火焰之刃"),
        ("雨夜", "古街", "灯笼", "青石板", "潜行", "密探"),
    ]
    vec = [0.05] * dim
    for idx, keywords in enumerate(buckets):
        slot = idx % dim
        for kw in keywords:
            if kw in text:
                vec[slot] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


class _MockRagUpstream:
    def __init__(self) -> None:
        self.emb_dim = 4
        self.fail_embedding = False
        self.fail_rerank = False
        self.rerank_calls = 0
        self.rerank_boost_keyword: str | None = None
        self.seen_rerank_paths: list[str] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8"))

        if path.endswith("/embeddings"):
            if self.fail_embedding:
                return httpx.Response(503, json={"error": {"message": "embedding down"}})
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
                            "embedding": _lore_vector(str(t), dim=self.emb_dim),
                        }
                        for i, t in enumerate(texts)
                    ],
                },
            )

        if path.endswith("/rerank") or path.endswith("/text-rerank"):
            self.rerank_calls += 1
            self.seen_rerank_paths.append(path)
            if self.fail_rerank:
                return httpx.Response(502, json={"error": {"message": "rerank upstream failed"}})

            if path.endswith("/text-rerank"):
                docs = body["input"]["documents"]
                top_n = int(body.get("parameters", {}).get("top_n", len(docs)))
            else:
                docs = body["documents"]
                top_n = int(body.get("top_n", len(docs)))

            scored: list[dict[str, Any]] = []
            for idx, doc_text in enumerate(docs):
                if self.rerank_boost_keyword and self.rerank_boost_keyword in doc_text:
                    score = 0.985
                else:
                    score = round(max(0.1, 0.7 - idx * 0.05), 4)
                scored.append({"index": idx, "relevance_score": score})
            scored.sort(key=lambda item: item["relevance_score"], reverse=True)
            scored = scored[:top_n]

            if path.endswith("/text-rerank"):
                return httpx.Response(200, json={"output": {"results": scored}})
            return httpx.Response(200, json={"results": scored})

        return httpx.Response(404, json={"error": {"message": f"unknown path {path}"}})


def test_jieba_segmentation_and_safe_fts_query_builder() -> None:
    seg = segment_text_for_fts("苍穹议会在星陨纪元守护天空圣殿！")
    assert "苍穹" in seg
    assert "天空" in seg or "圣殿" in seg

    # Special FTS5 syntax chars & operators must be quoted safely.
    and_q, or_q, terms = build_fts_match_queries('林风眠 NOT "反目" (v2.0) - 测试*')
    assert and_q is not None and or_q is not None
    assert len(terms) >= 2
    assert '"not"' in and_q.lower() or all('"' in part for part in and_q.split(" AND "))


def test_hybrid_lore_rag_chinese_proper_nouns_semantic_and_rerank(tmp_path: Path) -> None:
    upstream = _MockRagUpstream()
    transport = httpx.MockTransport(upstream.handle)
    app = create_app(_make_settings(tmp_path), model_transport=transport)

    with TestClient(app) as client:
        _configure_models(client, emb_enabled=True, emb_dim=4, rerank_enabled=False)
        game = _create_game(client, "星陨物语")
        other_game = _create_game(client, "隔离对照组")
        game_id = game["id"]

        md_story = """# 第一章 天空圣殿的陨落

星陨纪元开启之夜，苍穹议会的星核发生失控过载，天空圣殿从云海坠落至北部荒原。

## 誓言破碎

年轻骑士林风眠在长老密谋夺权后选择与苍穹议会决裂，独自潜入禁书库带走了星图残页。

# 第二章 兵器谱

## 传奇武器

古老铁匠在火山熔炉中锻造出传说神器赤炎剑，其火焰之刃能斩断星核屏障。
"""
        md_side = """# 支线 隐秘暗巷

雨夜的古街青石板倒映着昏暗灯笼，密探在屋檐阴影中悄然潜行，接头暗号为「青鸾」。
"""
        up1 = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("main.md", md_story.encode("utf-8"), "text/markdown"))],
            data={"category": "main_story"},
        )
        assert up1.status_code == 200, up1.text
        job1 = _wait_for_job(client, game_id, up1.json()["jobId"])
        assert job1["status"] == "done"
        main_doc_id = up1.json()["items"][0]["documentId"]

        up2 = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("side.md", md_side.encode("utf-8"), "text/markdown"))],
            data={"category": "side_quest"},
        )
        assert up2.status_code == 200, up2.text
        job2 = _wait_for_job(client, game_id, up2.json()["jobId"])
        assert job2["status"] == "done"
        side_doc_id = up2.json()["items"][0]["documentId"]

        # Verify document list reports full chunk vector coverage.
        docs_list = client.get(f"/api/v1/games/{game_id}/documents").json()
        assert docs_list["indexStatus"] == "ready"
        assert docs_list["totalChunkCount"] >= 4
        assert docs_list["indexedChunkCount"] == docs_list["totalChunkCount"]
        assert docs_list["pendingChunkCount"] == 0
        assert docs_list["errorChunkCount"] == 0

        # 1. Exact Chinese proper noun search (hits via FTS5 + vector RRF).
        res_noun = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "赤炎剑", "mode": "lore", "topK": 5},
        )
        assert res_noun.status_code == 200, res_noun.text
        body_noun = res_noun.json()
        assert body_noun["meta"]["usedFts"] is True
        assert body_noun["meta"]["usedVector"] is True
        assert body_noun["meta"]["usedRerank"] is False
        assert len(body_noun["lore"]) >= 1
        top_noun = body_noun["lore"][0]
        assert "赤炎剑" in top_noun["content"]
        assert "兵器谱" in top_noun["headingPath"]
        assert top_noun["documentId"] == main_doc_id
        assert top_noun["ftsRank"] == 1
        assert top_noun["rrfScore"] > 0

        # 2. Pure semantic synonym sentence (no literal keyword match: "反目内讧与背叛").
        res_sem = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "为什么角色之间反目内讧产生背叛？", "mode": "lore", "topK": 5},
        )
        assert res_sem.status_code == 200, res_sem.text
        top_sem = res_sem.json()["lore"][0]
        assert "林风眠" in top_sem["content"]
        assert top_sem["vectorRank"] == 1

        # 3. Category & documentId filtering.
        res_cat = client.post(
            f"/api/v1/games/{game_id}/search",
            json={
                "query": "雨夜灯笼密探",
                "mode": "lore",
                "category": "side_quest",
                "documentId": side_doc_id,
                "topK": 5,
            },
        )
        assert res_cat.status_code == 200, res_cat.text
        assert len(res_cat.json()["lore"]) == 1
        assert res_cat.json()["lore"][0]["documentId"] == side_doc_id
        assert res_cat.json()["lore"][0]["documentCategory"] == "side_quest"

        # 4. Special FTS5 characters must never crash query parsing.
        res_special = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": '「青鸾」 NOT "错误" - (test*)', "mode": "lore", "topK": 5},
        )
        assert res_special.status_code == 200, res_special.text
        assert any("青鸾" in hit["content"] for hit in res_special.json()["lore"])

        # 5. Optional Rerank (standard /rerank) reorders fused candidates cleanly.
        _configure_models(client, emb_enabled=True, emb_dim=4, rerank_enabled=True)
        upstream.rerank_boost_keyword = "青鸾"
        res_rr = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "赤炎剑与密探接头", "mode": "lore", "topK": 4},
        )
        assert res_rr.status_code == 200, res_rr.text
        rr_body = res_rr.json()
        assert rr_body["meta"]["usedRerank"] is True
        assert rr_body["lore"][0]["rerankScore"] == 0.985
        assert "青鸾" in rr_body["lore"][0]["content"]

        # useRerank=False overrides global rerank.enabled=True.
        prev_rr_calls = upstream.rerank_calls
        res_no_rr = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "赤炎剑", "mode": "lore", "topK": 3, "useRerank": False},
        )
        assert res_no_rr.status_code == 200
        assert res_no_rr.json()["meta"]["usedRerank"] is False
        assert upstream.rerank_calls == prev_rr_calls

        # DashScope /text-rerank endpoint compatibility.
        _configure_models(
            client,
            emb_enabled=True,
            emb_dim=4,
            rerank_enabled=True,
            rerank_base_url="https://mock.local/api/v1/services/rerank/text-rerank/text-rerank",
            rerank_model="gte-rerank",
        )
        res_dash = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "赤炎剑与密探接头", "mode": "lore", "topK": 3},
        )
        assert res_dash.status_code == 200, res_dash.text
        assert res_dash.json()["meta"]["usedRerank"] is True
        assert upstream.seen_rerank_paths[-1].endswith("/text-rerank")

        # Rerank upstream failure gracefully falls back to RRF with explicit warning.
        upstream.fail_rerank = True
        res_rr_fail = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "赤炎剑", "mode": "lore", "topK": 3},
        )
        assert res_rr_fail.status_code == 200, res_rr_fail.text
        rr_fail_body = res_rr_fail.json()
        assert rr_fail_body["meta"]["usedRerank"] is False
        assert "回退至 RRF" in (rr_fail_body["meta"]["warning"] or "")
        assert "赤炎剑" in rr_fail_body["lore"][0]["content"]

        # Strict physical isolation: other game has zero hits.
        res_other = client.post(
            f"/api/v1/games/{other_game['id']}/search",
            json={"query": "赤炎剑", "mode": "lore", "topK": 5},
        )
        assert res_other.status_code == 200
        assert res_other.json()["lore"] == []


def test_chunk_crud_incremental_index_and_reparse_manual_edit_protection(tmp_path: Path) -> None:
    upstream = _MockRagUpstream()
    transport = httpx.MockTransport(upstream.handle)
    app = create_app(_make_settings(tmp_path), model_transport=transport)

    with TestClient(app) as client:
        _configure_models(client, emb_enabled=True, emb_dim=4)
        game = _create_game(client, "精修保护测试")
        other_game = _create_game(client, "外部游戏")
        game_id = game["id"]

        hero = _create_entity(client, game_id, "林风眠")
        foreign_hero = _create_entity(client, other_game["id"], "跨库角色")

        raw_md = (
            "# 序章\n\n第一段原始设定内容，描述古代王国起源。\n\n"
            "# 第二章\n\n第二段原始设定内容，描述边境要塞。\n"
        )
        up = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("lore.md", raw_md.encode("utf-8"), "text/markdown"))],
            data={"category": "worldview"},
        )
        assert up.status_code == 200, up.text
        _wait_for_job(client, game_id, up.json()["jobId"])
        doc_id = up.json()["items"][0]["documentId"]

        chunks_before = client.get(f"/api/v1/games/{game_id}/documents/{doc_id}/chunks").json()
        assert chunks_before["totalAll"] == 2
        assert chunks_before["manualEditedCount"] == 0
        c0 = chunks_before["items"][0]
        c1 = chunks_before["items"][1]

        # Reject cross-game entity ID in linkedEntityIds (hard isolation guard).
        bad_link = client.patch(
            f"/api/v1/games/{game_id}/chunks/{c0['id']}",
            json={"linkedEntityIds": [foreign_hero["id"]]},
        )
        assert bad_link.status_code == 404
        assert bad_link.json()["error"]["code"] == "ENTITY_NOT_FOUND"

        # 1. Edit chunk c0 -> marks isManualEdited=True & immediately searchable by new term.
        edit_res = client.patch(
            f"/api/v1/games/{game_id}/chunks/{c0['id']}",
            json={
                "headingPath": "序章 / 修订版",
                "content": "修订后设定：玄霜古塔是林风眠的真正诞生地。",
                "linkedEntityIds": [hero["id"]],
            },
        )
        assert edit_res.status_code == 200, edit_res.text
        edited = edit_res.json()
        assert edited["isManualEdited"] is True
        assert edited["embeddingStatus"] == "ready"
        assert edited["vectorSync"]["status"] == "synced"
        assert edited["linkedEntityIds"] == [hero["id"]]

        # Search immediately hits edited text and no longer hits replaced term.
        hit_new = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "玄霜古塔", "mode": "lore", "topK": 5},
        ).json()
        assert hit_new["lore"][0]["chunkId"] == c0["id"]
        assert hit_new["lore"][0]["isManualEdited"] is True
        assert hit_new["lore"][0]["linkedEntityIds"] == [hero["id"]]

        # 2. Insert a new manual chunk right AFTER c0 -> seqIndex becomes 1, old c1 shifts to 2.
        add_res = client.post(
            f"/api/v1/games/{game_id}/documents/{doc_id}/chunks",
            json={
                "headingPath": "序章 / 补充注记",
                "content": "人工新增注记：秘银徽章仅授予苍穹议会首席护卫。",
                "linkedEntityIds": [hero["id"]],
                "afterChunkId": c0["id"],
            },
        )
        assert add_res.status_code == 201, add_res.text
        added = add_res.json()
        assert added["seqIndex"] == 1
        assert added["isManualEdited"] is True
        assert added["embeddingStatus"] == "ready"

        chunks_mid = client.get(f"/api/v1/games/{game_id}/documents/{doc_id}/chunks").json()
        assert [item["seqIndex"] for item in chunks_mid["items"]] == [0, 1, 2]
        assert [item["id"] for item in chunks_mid["items"]] == [c0["id"], added["id"], c1["id"]]
        assert chunks_mid["manualEditedCount"] == 2

        hit_added = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "秘银徽章", "mode": "lore", "topK": 3},
        ).json()
        assert hit_added["lore"][0]["chunkId"] == added["id"]

        # 3. Delete added chunk -> compacts seqIndex back to [0, 1] and removes from search.
        del_res = client.delete(f"/api/v1/games/{game_id}/chunks/{added['id']}")
        assert del_res.status_code == 200, del_res.text
        assert del_res.json()["chunkCount"] == 2
        assert del_res.json()["manualEditedCount"] == 1

        hit_deleted = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "秘银徽章", "mode": "lore", "topK": 3},
        ).json()
        assert all(item["chunkId"] != added["id"] for item in hit_deleted["lore"])

        # 4. Reparse with default overwriteManual=False MUST reject with 409 and preserve edits!
        blocked = client.post(
            f"/api/v1/games/{game_id}/documents/{doc_id}/reparse",
            json={"overwriteManual": False},
        )
        assert blocked.status_code == 409, blocked.text
        err_body = blocked.json()["error"]
        assert err_body["code"] == "MANUAL_EDITED_CHUNKS_EXIST"
        assert err_body["details"]["manualEditedCount"] == 1

        # Verify manual edit is completely untouched after 409 block.
        still_protected = client.get(
            f"/api/v1/games/{game_id}/documents/{doc_id}/chunks"
        ).json()
        assert still_protected["items"][0]["content"] == (
            "修订后设定：玄霜古塔是林风眠的真正诞生地。"
        )
        assert still_protected["manualEditedCount"] == 1

        # 5. Reparse with explicit overwriteManual=True overwrites cleanly & resets manual count.
        reparse_ok = client.post(
            f"/api/v1/games/{game_id}/documents/{doc_id}/reparse",
            json={"overwriteManual": True, "chunkSize": 500, "chunkOverlap": 50},
        )
        assert reparse_ok.status_code == 200, reparse_ok.text
        assert reparse_ok.json()["overwroteManualCount"] == 1
        r_job = _wait_for_job(client, game_id, reparse_ok.json()["jobId"])
        assert r_job["status"] == "done"

        chunks_after = client.get(f"/api/v1/games/{game_id}/documents/{doc_id}/chunks").json()
        assert chunks_after["manualEditedCount"] == 0
        assert "古代王国起源" in chunks_after["items"][0]["content"]

        # Reparse again when manualEditedCount == 0 succeeds directly without overwriteManual=True.
        reparse_clean = client.post(
            f"/api/v1/games/{game_id}/documents/{doc_id}/reparse",
            json={},
        )
        assert reparse_clean.status_code == 200, reparse_clean.text
        _wait_for_job(client, game_id, reparse_clean.json()["jobId"])


def test_dimension_mismatch_fts_degradation_and_full_db_reindex_recovery(tmp_path: Path) -> None:
    upstream = _MockRagUpstream()
    upstream.emb_dim = 4
    transport = httpx.MockTransport(upstream.handle)
    app = create_app(_make_settings(tmp_path), model_transport=transport)

    with TestClient(app) as client:
        # Step A: Upload a document BEFORE configuring Embedding -> graceful degradation to FTS5!
        _configure_models(client, emb_enabled=False)
        game = _create_game(client, "维度切换全库重建测试")
        game_id = game["id"]

        md_text = "# 古代编年史\n\n星陨纪元中，苍穹议会在云端锻造了星核引擎。\n"
        up_doc = client.post(
            f"/api/v1/games/{game_id}/documents/upload",
            files=[("files", ("chronicle.md", md_text.encode("utf-8"), "text/markdown"))],
            data={"category": "worldview"},
        )
        assert up_doc.status_code == 200, up_doc.text
        doc_job = _wait_for_job(client, game_id, up_doc.json()["jobId"])
        assert doc_job["status"] == "done"
        assert "中文关键词索引" in doc_job["message"]

        # Even without Embedding, FTS5 search works immediately with explicit warning!
        fts_only = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "星核引擎", "mode": "lore", "topK": 5},
        )
        assert fts_only.status_code == 200, fts_only.text
        fts_body = fts_only.json()
        assert fts_body["meta"]["usedFts"] is True
        assert fts_body["meta"]["usedVector"] is False
        assert fts_body["meta"]["degradedToFts"] is True
        assert "尚未配置 Embedding" in (fts_body["meta"]["warning"] or "")
        assert len(fts_body["lore"]) == 1

        # Step B: Configure 4D Embedding + upload an asset + run /reindex for chunks & assets.
        _configure_models(client, emb_enabled=True, emb_dim=4, emb_model="emb-4d")
        up_asset = client.post(
            f"/api/v1/games/{game_id}/assets/upload",
            files=[("files", ("street.png", _make_image_bytes(), "image/png"))],
        )
        assert up_asset.status_code == 200
        asset_id = up_asset.json()["items"][0]["asset"]["id"]
        patch_asset = client.patch(
            f"/api/v1/games/{game_id}/assets/{asset_id}",
            json={"vlmCaption": "雨夜古街灯笼倒影与青石板", "tags": ["雨夜", "古街"]},
        )
        assert patch_asset.status_code == 200

        reindex_4d = client.post(f"/api/v1/games/{game_id}/reindex")
        assert reindex_4d.status_code == 200, reindex_4d.text
        r_job_4d = _wait_for_job(client, game_id, reindex_4d.json()["jobId"])
        assert r_job_4d["status"] == "done"
        assert r_job_4d["total"] == 2  # 1 chunk + 1 asset
        assert r_job_4d["done"] == 2

        docs_4d = client.get(f"/api/v1/games/{game_id}/documents").json()
        assert docs_4d["indexStatus"] == "ready"
        assert docs_4d["embeddingDim"] == 4
        assert docs_4d["indexedChunkCount"] == 1

        # Step C: Switch global Embedding to 8D -> dim_mismatch detected everywhere!
        upstream.emb_dim = 8
        _configure_models(client, emb_enabled=True, emb_dim=8, emb_model="emb-8d")

        docs_mm = client.get(f"/api/v1/games/{game_id}/documents").json()
        assert docs_mm["indexStatus"] == "dim_mismatch"
        assert docs_mm["embeddingDim"] == 4
        assert docs_mm["globalEmbeddingDim"] == 8

        # mode="lore" degrades cleanly to FTS5 while surfacing embeddingMismatch=True & warning.
        lore_mm = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "苍穹议会", "mode": "lore", "topK": 5},
        )
        assert lore_mm.status_code == 200, lore_mm.text
        lore_mm_body = lore_mm.json()
        assert lore_mm_body["meta"]["embeddingMismatch"] is True
        assert lore_mm_body["meta"]["degradedToFts"] is True
        assert lore_mm_body["meta"]["usedFts"] is True
        assert lore_mm_body["meta"]["usedVector"] is False
        assert len(lore_mm_body["lore"]) == 1

        # mode="all" also returns FTS5 lore hits cleanly with embeddingMismatch=True.
        all_mm = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "苍穹议会", "mode": "all", "topK": 5},
        )
        assert all_mm.status_code == 200, all_mm.text
        assert all_mm.json()["meta"]["embeddingMismatch"] is True
        assert len(all_mm.json()["lore"]) == 1

        # Step D: One-click /reindex rebuilds BOTH chunks_vec and assets_vec at 8D!
        reindex_8d = client.post(f"/api/v1/games/{game_id}/reindex")
        assert reindex_8d.status_code == 200, reindex_8d.text
        r_job_8d = _wait_for_job(client, game_id, reindex_8d.json()["jobId"])
        assert r_job_8d["status"] == "done"
        assert r_job_8d["total"] == 2
        assert r_job_8d["done"] == 2

        docs_8d = client.get(f"/api/v1/games/{game_id}/documents").json()
        assert docs_8d["indexStatus"] == "ready"
        assert docs_8d["embeddingDim"] == 8
        assert docs_8d["indexedChunkCount"] == 1

        all_8d = client.post(
            f"/api/v1/games/{game_id}/search",
            json={"query": "雨夜古街与星核引擎", "mode": "all", "topK": 5},
        )
        assert all_8d.status_code == 200, all_8d.text
        all_body = all_8d.json()
        assert all_body["meta"]["embeddingMismatch"] is False
        assert all_body["meta"]["usedVector"] is True
        assert all_body["meta"]["usedFts"] is True
        assert all_body["meta"]["embeddingDim"] == 8
        assert len(all_body["lore"]) == 1
        assert len(all_body["assets"]) == 1
