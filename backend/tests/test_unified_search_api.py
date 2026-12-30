"""Tests for unified per-game search (POST /api/v1/games/{gameId}/search) in P3 Task 9."""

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


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def _create_game(client: TestClient, name: str, art_style_anchor: str = "") -> dict[str, Any]:
    res = client.post(
        "/api/v1/games",
        json={"name": name, "artStyleAnchor": art_style_anchor},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _create_entity(
    client: TestClient,
    game_id: str,
    *,
    entity_type: str,
    name: str,
    aliases: list[str] | None = None,
    faction: str = "",
    summary: str = "",
    personality_speech: str = "",
    visual_anchor: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    res = client.post(
        f"/api/v1/games/{game_id}/entities",
        json={
            "type": entity_type,
            "name": name,
            "aliases": aliases or [],
            "faction": faction,
            "summary": summary,
            "personalitySpeech": personality_speech,
            "visualAnchor": visual_anchor,
            "extra": extra or {},
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _create_relation(
    client: TestClient,
    game_id: str,
    *,
    source_id: str,
    target_id: str,
    relation_type: str,
    description: str = "",
    stage: str = "",
) -> dict[str, Any]:
    res = client.post(
        f"/api/v1/games/{game_id}/relations",
        json={
            "sourceEntityId": source_id,
            "targetEntityId": target_id,
            "relationType": relation_type,
            "description": description,
            "stage": stage,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _make_image_bytes(color: tuple[int, int, int, int]) -> bytes:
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


def _semantic_vec(text: str, dim: int = 4) -> list[float]:
    buckets = [
        ("林风眠", "苍穹议会", "决裂", "背叛", "星图", "高马尾", "风衣", "长枪"),
        ("赤炎剑", "熔炉", "铁匠", "火焰", "神器", "战损"),
        ("雨夜", "古街", "灯笼", "青石板", "青鸾", "潜行"),
        ("冰原", "极光", "雪狼", "霜刃"),
    ]
    vec = [0.05] * dim
    for idx, keywords in enumerate(buckets):
        slot = idx % dim
        for kw in keywords:
            if kw in text:
                vec[slot] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


class _MockSearchUpstream:
    def __init__(self) -> None:
        self.emb_dim = 4
        self.fail_embedding = False
        self.rerank_calls = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8"))

        if path.endswith("/embeddings"):
            if self.fail_embedding:
                return httpx.Response(503, json={"error": {"message": "embedding unavailable"}})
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
                        0.96 if "决裂" in doc else round(max(0.2, 0.7 - idx * 0.1), 4)
                    ),
                }
                for idx, doc in enumerate(docs)
            ]
            scored.sort(key=lambda item: item["relevance_score"], reverse=True)
            return httpx.Response(200, json={"results": scored[:top_n]})

        return httpx.Response(404, json={"error": {"message": f"unknown path {path}"}})


def _seed_two_isolated_games(client: TestClient) -> dict[str, Any]:
    game_a = _create_game(client, "星陨物语", art_style_anchor="冷青水墨厚涂")
    game_b = _create_game(client, "极光纪元", art_style_anchor="赛博冷冽写实")
    gid_a = game_a["id"]
    gid_b = game_b["id"]

    # Game A entities + relations
    lin = _create_entity(
        client,
        gid_a,
        entity_type="character",
        name="林风眠",
        aliases=["夜鸦骑士", "断誓者"],
        faction="苍穹议会",
        summary="原苍穹议会年轻骑士，因揭露长老密谋夺权而踏上流亡之路。",
        personality_speech="言辞克制冷静，习惯短句陈述事实，危急时刻优先保护同伴。",
        visual_anchor="黑发束高马尾，青黑立领风衣配暗金盘扣，左耳单枚玉坠，手持长枪。",
        extra={"武器": "寒星长枪", "称号年代": "星陨历三年"},
    )
    council = _create_entity(
        client,
        gid_a,
        entity_type="faction",
        name="苍穹议会",
        aliases=["云海议庭"],
        summary="掌控星核与天空圣殿的古老执政议会。",
        visual_anchor="深青与素白制式长袍，胸口佩戴折翼飞鸟铜徽。",
    )
    shen = _create_entity(
        client,
        gid_a,
        entity_type="character",
        name="沈夜",
        aliases=["执律官"],
        faction="苍穹议会",
        summary="议会首席执律官，受命追捕流亡骑士。",
        visual_anchor="银白短发，猩红内衬披风，右眼佩戴单片测距镜。",
    )
    sword = _create_entity(
        client,
        gid_a,
        entity_type="prop",
        name="赤炎剑",
        aliases=["焚星之刃"],
        faction="铁匠行会",
        summary="火山熔炉锻造的传奇神器，能斩断星核屏障。",
        visual_anchor="暗红黑曜石剑身缠绕炽热火焰纹路。",
    )
    alley = _create_entity(
        client,
        gid_a,
        entity_type="scene",
        name="雨夜古街",
        summary="潜行者与情报贩子频繁出没的旧城石板街区。",
        visual_anchor="湿润青石板路，昏黄灯笼倒映积水，雾气弥漫。",
    )

    _create_relation(
        client,
        gid_a,
        source_id=lin["id"],
        target_id=council["id"],
        relation_type="决裂",
        description="因长老密谋夺权并隐瞒星核过载真相而彻底反目",
        stage="第一章 陨落之夜",
    )
    _create_relation(
        client,
        gid_a,
        source_id=lin["id"],
        target_id=shen["id"],
        relation_type="宿敌",
        description="昔日同袍，如今一逃一追立场彻底对立",
        stage="流亡篇",
    )
    _create_relation(
        client,
        gid_a,
        source_id=lin["id"],
        target_id=sword["id"],
        relation_type="持有",
        description="在火山遗迹取得赤炎剑以破除屏障",
        stage="第二章",
    )

    # Game A assets bound to entities
    up_lin_img = client.post(
        f"/api/v1/games/{gid_a}/assets/upload",
        files=[("files", ("lin_portrait.png", _make_image_bytes((30, 50, 90, 255)), "image/png"))],
        data={"entityId": lin["id"], "assetRole": "default_portrait", "autoVlm": "false"},
    )
    assert up_lin_img.status_code == 200, up_lin_img.text
    lin_asset_id = up_lin_img.json()["items"][0]["asset"]["id"]
    client.patch(
        f"/api/v1/games/{gid_a}/assets/{lin_asset_id}",
        json={
            "tags": ["高马尾", "风衣", "立绘"],
            "vlmCaption": (
                "冷青水墨风格角色立绘，黑发高马尾骑士身着青黑立领风衣，手持长枪立于云海前。"
            ),
        },
    )

    up_sword_img = client.post(
        f"/api/v1/games/{gid_a}/assets/upload",
        files=[("files", ("red_sword.png", _make_image_bytes((200, 40, 30, 255)), "image/png"))],
        data={"entityId": sword["id"], "assetRole": "prop_ref", "autoVlm": "false"},
    )
    assert up_sword_img.status_code == 200, up_sword_img.text
    sword_asset_id = up_sword_img.json()["items"][0]["asset"]["id"]
    client.patch(
        f"/api/v1/games/{gid_a}/assets/{sword_asset_id}",
        json={
            "tags": ["火焰", "神器", "武器"],
            "vlmCaption": "火山熔炉中燃烧的赤炎剑道具概念参考图，火焰纹路耀眼。",
        },
    )

    up_alley_img = client.post(
        f"/api/v1/games/{gid_a}/assets/upload",
        files=[("files", ("rain_alley.png", _make_image_bytes((20, 80, 120, 255)), "image/png"))],
        data={"entityId": alley["id"], "assetRole": "scene_ref", "autoVlm": "false"},
    )
    assert up_alley_img.status_code == 200, up_alley_img.text
    alley_asset_id = up_alley_img.json()["items"][0]["asset"]["id"]
    client.patch(
        f"/api/v1/games/{gid_a}/assets/{alley_asset_id}",
        json={
            "tags": ["雨夜", "灯笼", "古街"],
            "vlmCaption": "细雨中的古街青石板场景参考图，昏黄灯笼微光映出雨幕。",
        },
    )

    # Game A documents
    md_main = """# 第一章 陨落之夜

## 誓言破碎

年轻骑士林风眠察觉苍穹议会长老密谋夺权，在天空圣殿坠落前夕毅然与议会决裂，携星图残页遁入荒原。

# 第二章 兵器谱

## 赤炎锻造

火山深处的古老熔炉锻造出传奇武器赤炎剑，炽热火焰可撕裂星核屏障。
"""
    md_side = """# 支线 暗巷情报

雨夜古街的灯笼下，密探低声交换名为青鸾的情报密信，却未提及林风眠的行踪。
"""
    doc1 = client.post(
        f"/api/v1/games/{gid_a}/documents/upload",
        files=[("files", ("main_story.md", md_main.encode("utf-8"), "text/markdown"))],
        data={"category": "main_story"},
    )
    assert doc1.status_code == 200, doc1.text
    _wait_for_job(client, gid_a, doc1.json()["jobId"])
    main_doc_id = doc1.json()["items"][0]["documentId"]

    doc2 = client.post(
        f"/api/v1/games/{gid_a}/documents/upload",
        files=[("files", ("side_alley.md", md_side.encode("utf-8"), "text/markdown"))],
        data={"category": "side_quest"},
    )
    assert doc2.status_code == 200, doc2.text
    _wait_for_job(client, gid_a, doc2.json()["jobId"])

    # Link first chunk of main_story explicitly to council entity to test lore_link signal
    chunks_res = client.get(f"/api/v1/games/{gid_a}/documents/{main_doc_id}/chunks")
    assert chunks_res.status_code == 200
    first_chunk_id = chunks_res.json()["items"][0]["id"]
    client.patch(
        f"/api/v1/games/{gid_a}/chunks/{first_chunk_id}",
        json={"linkedEntityIds": [lin["id"], council["id"]]},
    )

    # Game B completely separate universe
    wolf = _create_entity(
        client,
        gid_b,
        entity_type="character",
        name="霜狼首领",
        aliases=["极光行者"],
        faction="北境冰原",
        summary="驻守极光冰原的机械义体猎手。",
        visual_anchor="冰蓝护目镜与白色防寒机甲，手持霜刃。",
    )
    doc_b = client.post(
        f"/api/v1/games/{gid_b}/documents/upload",
        files=[
            (
                "files",
                (
                    "aurora.md",
                    "# 极光纪元\n\n北境冰原的霜狼首领在极光爆发夜启动了霜刃协议。".encode(),
                    "text/markdown",
                ),
            )
        ],
        data={"category": "worldview"},
    )
    assert doc_b.status_code == 200
    _wait_for_job(client, gid_b, doc_b.json()["jobId"])

    return {
        "game_a": game_a,
        "game_b": game_b,
        "lin": lin,
        "council": council,
        "shen": shen,
        "sword": sword,
        "alley": alley,
        "wolf": wolf,
        "lin_asset_id": lin_asset_id,
        "sword_asset_id": sword_asset_id,
        "alley_asset_id": alley_asset_id,
    }


def test_unified_three_column_search_and_zero_cross_game_leakage(tmp_path: Path) -> None:
    upstream = _MockSearchUpstream()
    app = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(upstream.handle))

    with TestClient(app) as client:
        _configure_models(client, emb_enabled=True, emb_dim=4, rerank_enabled=True)
        seeded = _seed_two_isolated_games(client)
        gid_a = seeded["game_a"]["id"]
        gid_b = seeded["game_b"]["id"]

        # Natural-language creative query should populate all 3 columns simultaneously.
        res_a = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={
                "query": "林风眠为什么和苍穹议会决裂，他穿青黑风衣拿长枪的形象是什么？",
                "mode": "all",
                "topK": 8,
            },
        )
        assert res_a.status_code == 200, res_a.text
        data_a = res_a.json()

        # Left column: lore hits with rerank + highlighting + chunk edit metadata
        assert len(data_a["lore"]) >= 1
        top_lore = data_a["lore"][0]
        assert "林风眠" in top_lore["content"]
        assert "决裂" in top_lore["content"]
        assert top_lore["documentTitle"] == "main_story"
        assert top_lore["headingPath"]
        assert len(top_lore["matchedTerms"]) >= 1
        assert top_lore["embeddingStatus"] in ("ready", "pending", "error")
        assert data_a["meta"]["usedRerank"] is True
        assert data_a["meta"]["usedVector"] is True
        assert data_a["meta"]["usedFts"] is True
        assert data_a["meta"]["usedAssetVector"] is True
        assert data_a["meta"]["assetsDegradedToLexical"] is False
        assert data_a["meta"]["totalEntityCount"] == 5

        # Middle column: entities with name/visual/relation hits, relation summaries & bound thumbs
        entity_hits = data_a["entities"]
        entity_ids = [h["entity"]["id"] for h in entity_hits]
        assert seeded["lin"]["id"] in entity_ids
        assert seeded["council"]["id"] in entity_ids
        # 1-hop relation neighbor 沈夜 should also be recalled via relation web propagation
        assert seeded["shen"]["id"] in entity_ids

        lin_hit = next(h for h in entity_hits if h["entity"]["id"] == seeded["lin"]["id"])
        assert "name" in lin_hit["matchSources"]
        assert "visual_anchor" in lin_hit["matchSources"]
        assert len(lin_hit["relations"]) >= 2
        assert len(lin_hit["assets"]) == 1
        assert lin_hit["assets"][0]["assetId"] == seeded["lin_asset_id"]
        assert lin_hit["entity"]["coverThumbUrl"] == (
            f"/api/v1/games/{gid_a}/assets/{seeded['lin_asset_id']}/thumb"
        )

        shen_hit = next(h for h in entity_hits if h["entity"]["id"] == seeded["shen"]["id"])
        assert "relation" in shen_hit["matchSources"]

        # Right column: semantic visual asset hits rank 林风眠 portrait first
        assert len(data_a["assets"]) >= 1
        assert data_a["assets"][0]["asset"]["id"] == seeded["lin_asset_id"]
        assert data_a["assets"][0]["matchMode"] == "vector"

        # Switching to Game B with the exact same query MUST have zero Game A leakage!
        res_b = client.post(
            f"/api/v1/games/{gid_b}/search",
            json={
                "query": "林风眠为什么和苍穹议会决裂，他穿青黑风衣拿长枪的形象是什么？",
                "mode": "all",
                "topK": 8,
            },
        )
        assert res_b.status_code == 200, res_b.text
        data_b = res_b.json()
        assert all("林风眠" not in item["content"] for item in data_b["lore"])
        assert all(
            item["entity"]["id"] not in {seeded["lin"]["id"], seeded["council"]["id"]}
            for item in data_b["entities"]
        )
        assert data_b["assets"] == []
        assert data_b["meta"]["totalEntityCount"] == 1


def test_entity_alias_visual_extra_and_cross_channel_filters(tmp_path: Path) -> None:
    upstream = _MockSearchUpstream()
    app = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(upstream.handle))

    with TestClient(app) as client:
        _configure_models(client, emb_enabled=True, emb_dim=4, rerank_enabled=False)
        seeded = _seed_two_isolated_games(client)
        gid_a = seeded["game_a"]["id"]

        # 1. Alias match in entities-only mode ("夜鸦骑士" -> 林风眠)
        alias_res = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={"query": "夜鸦骑士是谁", "mode": "entities", "topK": 5},
        )
        assert alias_res.status_code == 200, alias_res.text
        alias_data = alias_res.json()
        assert alias_data["lore"] == []
        assert alias_data["assets"] == []
        assert alias_data["entities"][0]["entity"]["id"] == seeded["lin"]["id"]
        assert "alias" in alias_data["entities"][0]["matchSources"]

        # 2. Extra field + visual anchor match ("寒星长枪" / "单枚玉坠")
        extra_res = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={"query": "寒星长枪 单枚玉坠", "mode": "entities", "topK": 5},
        )
        assert extra_res.status_code == 200
        top_e = extra_res.json()["entities"][0]
        assert top_e["entity"]["id"] == seeded["lin"]["id"]
        assert "extra" in top_e["matchSources"]
        assert "visual_anchor" in top_e["matchSources"]

        # 3. entityType filter restricts entities column to props only
        type_res = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={"query": "林风眠 火焰 神器", "mode": "all", "entityType": "prop"},
        )
        assert type_res.status_code == 200
        assert len(type_res.json()["entities"]) >= 1
        assert all(item["entity"]["type"] == "prop" for item in type_res.json()["entities"])
        assert type_res.json()["entities"][0]["entity"]["id"] == seeded["sword"]["id"]

        # 4. entityId cross-channel focus filter: scopes assets, entities (+1-hop), and lore
        focus_res = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={
                "query": "火焰 决裂 雨夜",
                "mode": "all",
                "entityId": seeded["sword"]["id"],
            },
        )
        assert focus_res.status_code == 200, focus_res.text
        fdata = focus_res.json()
        # Lore chunks must reference 赤炎剑 (and exclude 雨夜古街 side quest)
        assert len(fdata["lore"]) >= 1
        assert all("赤炎剑" in h["content"] for h in fdata["lore"])
        # Assets must only contain sword_asset_id
        assert len(fdata["assets"]) == 1
        assert fdata["assets"][0]["asset"]["id"] == seeded["sword_asset_id"]
        # Entities must only contain sword and its 1-hop neighbor (lin), NOT alley or shen
        returned_eids = {h["entity"]["id"] for h in fdata["entities"]}
        assert seeded["sword"]["id"] in returned_eids
        assert returned_eids.issubset({seeded["sword"]["id"], seeded["lin"]["id"]})

        # 5. Foreign game entityId filter must return zero results (strict physical isolation)
        foreign_res = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={
                "query": "林风眠 决裂",
                "mode": "all",
                "entityId": seeded["wolf"]["id"],
            },
        )
        assert foreign_res.status_code == 200
        assert foreign_res.json()["lore"] == []
        assert foreign_res.json()["entities"] == []
        assert foreign_res.json()["assets"] == []


def test_mode_all_non_silent_asset_lexical_fallback_and_strict_assets_mode(
    tmp_path: Path,
) -> None:
    upstream = _MockSearchUpstream()
    app = create_app(_make_settings(tmp_path), model_transport=httpx.MockTransport(upstream.handle))

    with TestClient(app) as client:
        # Scenario A: Embedding unconfigured -> mode="all" degrades BOTH lore & assets cleanly.
        _configure_models(client, emb_enabled=False, rerank_enabled=False)
        seeded = _seed_two_isolated_games(client)
        gid_a = seeded["game_a"]["id"]

        res_unconf = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={"query": "林风眠 青黑风衣 决裂", "mode": "all", "topK": 6},
        )
        assert res_unconf.status_code == 200, res_unconf.text
        d_unconf = res_unconf.json()
        assert d_unconf["meta"]["degradedToFts"] is True
        assert d_unconf["meta"]["assetsDegradedToLexical"] is True
        assert d_unconf["meta"]["usedAssetVector"] is False
        assert d_unconf["meta"]["assetWarning"]
        assert len(d_unconf["lore"]) >= 1
        assert len(d_unconf["entities"]) >= 1
        assert len(d_unconf["assets"]) >= 1
        assert d_unconf["assets"][0]["asset"]["id"] == seeded["lin_asset_id"]
        assert d_unconf["assets"][0]["matchMode"] == "lexical"
        assert len(d_unconf["assets"][0]["matchedTerms"]) >= 1

        # Scenario B: Index at 4D, then switch global config to 8D -> mismatch!
        _configure_models(client, emb_enabled=True, emb_dim=4)
        reindex_res = client.post(f"/api/v1/games/{gid_a}/reindex")
        assert reindex_res.status_code == 200
        _wait_for_job(client, gid_a, reindex_res.json()["jobId"])

        upstream.emb_dim = 8
        _configure_models(client, emb_enabled=True, emb_dim=8, emb_model="mock-emb-8d")

        # Strict mode="assets" MUST still raise 409 EMBEDDING_DIM_MISMATCH (Task 6 contract).
        strict_err = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={"query": "赤炎剑 火焰", "mode": "assets"},
        )
        assert strict_err.status_code == 409
        assert strict_err.json()["error"]["code"] == "EMBEDDING_DIM_MISMATCH"

        # mode="all" degrades both lore (FTS5) & assets (lexical) with embeddingMismatch=True.
        mismatch_all = client.post(
            f"/api/v1/games/{gid_a}/search",
            json={"query": "赤炎剑 火焰", "mode": "all"},
        )
        assert mismatch_all.status_code == 200, mismatch_all.text
        dm = mismatch_all.json()
        assert dm["meta"]["embeddingMismatch"] is True
        assert dm["meta"]["degradedToFts"] is True
        assert dm["meta"]["assetsDegradedToLexical"] is True
        assert dm["assets"][0]["asset"]["id"] == seeded["sword_asset_id"]
        assert dm["assets"][0]["matchMode"] == "lexical"
        assert any(h["entity"]["id"] == seeded["sword"]["id"] for h in dm["entities"])
