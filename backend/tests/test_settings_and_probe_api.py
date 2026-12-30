"""Tests for /api/v1/settings/models, /preferences, and /models/test probes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path / "data",
        frontend_dist_dir=tmp_path / "dist",
        cors_origins=["http://localhost:5173"],
    )


def test_models_settings_masking_partial_save_and_preferences(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))

    with TestClient(app) as client:
        # Initial defaults.
        initial = client.get("/api/v1/settings/models")
        assert initial.status_code == 200
        body = initial.json()
        assert body["embedding"]["isConfigured"] is False
        assert body["embedding"]["hasApiKey"] is False
        assert body["vlm"]["concurrency"] == 2
        assert body["rerank"]["enabled"] is False
        assert body["updatedAt"] is None

        # Step-by-step save: configure only Embedding (cloud key) without touching VLM/Rerank.
        save_emb = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "baseUrl": "https://api.siliconflow.cn/v1/",
                    "apiKey": "sk-silicon-secret9876",
                    "model": "BAAI/bge-m3",
                }
            },
        )
        assert save_emb.status_code == 200
        saved = save_emb.json()
        assert saved["embedding"]["baseUrl"] == "https://api.siliconflow.cn/v1"
        assert saved["embedding"]["apiKeyMasked"] == "sk-***9876"
        assert saved["embedding"]["hasApiKey"] is True
        assert saved["embedding"]["isConfigured"] is True
        assert "secret9876" not in json.dumps(saved)
        assert saved["vlm"]["isConfigured"] is False
        assert saved["updatedAt"] is not None

        # Update model without providing apiKey -> preserves stored key.
        keep_key = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "baseUrl": "https://api.siliconflow.cn/v1",
                    "model": "BAAI/bge-large-zh-v1.5",
                    "dimensions": 1024,
                }
            },
        )
        assert keep_key.status_code == 200
        assert keep_key.json()["embedding"]["apiKeyMasked"] == "sk-***9876"
        assert keep_key.json()["embedding"]["hasApiKey"] is True
        assert keep_key.json()["embedding"]["dimensions"] == 1024

        # Clear key explicitly with "" (e.g. switching to local Ollama without auth).
        clear_key = client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "baseUrl": "http://127.0.0.1:11434/v1",
                    "apiKey": "",
                    "model": "nomic-embed-text",
                    "dimensions": None,
                },
                "vlm": {
                    "baseUrl": "http://127.0.0.1:11434/v1",
                    "apiKey": "short",
                    "model": "qwen2.5vl:7b",
                    "concurrency": 4,
                },
            },
        )
        assert clear_key.status_code == 200
        cleared = clear_key.json()
        assert cleared["embedding"]["hasApiKey"] is False
        assert cleared["embedding"]["apiKeyMasked"] == ""
        assert cleared["embedding"]["dimensions"] is None
        assert cleared["vlm"]["hasApiKey"] is True
        assert cleared["vlm"]["apiKeyMasked"] == "*****"
        assert cleared["vlm"]["concurrency"] == 4

        # Validation: invalid URL & enabled rerank without required fields.
        bad_url = client.put(
            "/api/v1/settings/models",
            json={"embedding": {"baseUrl": "ftp://bad.host", "model": "m"}},
        )
        assert bad_url.status_code == 422

        bad_rerank = client.put(
            "/api/v1/settings/models",
            json={"rerank": {"enabled": True, "baseUrl": "", "model": ""}},
        )
        assert bad_rerank.status_code == 422

        # Preferences default & update.
        pref_init = client.get("/api/v1/settings/preferences")
        assert pref_init.status_code == 200
        assert pref_init.json() == {"theme": "light", "updatedAt": None}

        pref_put = client.put("/api/v1/settings/preferences", json={"theme": "dark"})
        assert pref_put.status_code == 200
        assert pref_put.json()["theme"] == "dark"
        assert pref_put.json()["updatedAt"] is not None

        assert client.get("/api/v1/settings/preferences").json()["theme"] == "dark"


def test_model_probe_embedding_vlm_rerank_and_error_diagnostics(tmp_path: Path) -> None:
    captured_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_requests.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "payload": payload,
            }
        )
        url = str(request.url)

        if url == "http://127.0.0.1:11434/v1/embeddings":
            return httpx.Response(
                200,
                json={"data": [{"index": 0, "embedding": [0.1] * 768}]},
            )
        if url == "https://cloud.example/v1/embeddings":
            return httpx.Response(
                200,
                json={"data": [{"index": 0, "embedding": [0.2] * 1536}]},
            )
        if url == "https://cloud.example/v1/chat/completions":
            return httpx.Response(
                200,
                json={"choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}}]},
            )
        if url == "https://silicon.example/v1/rerank":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": 0.96},
                        {"index": 1, "relevance_score": 0.04},
                    ]
                },
            )
        if url == "https://dashscope.example/api/v1/services/rerank/text-rerank/text-rerank":
            return httpx.Response(
                200,
                json={
                    "output": {
                        "results": [
                            {"index": 0, "relevance_score": 0.91},
                            {"index": 1, "relevance_score": 0.12},
                        ]
                    }
                },
            )
        if url == "https://authfail.example/v1/embeddings":
            return httpx.Response(
                401,
                json={"error": {"message": "Invalid API key provided"}},
            )
        if url == "https://timeout.example/v1/embeddings":
            raise httpx.ReadTimeout("upstream timed out")
        if url == "https://down.example/v1/embeddings":
            raise httpx.ConnectError("connection refused")
        if url == "https://badjson.example/v1/embeddings":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404, json={"message": "not found"})

    transport = httpx.MockTransport(handler)
    app = create_app(_make_settings(tmp_path), probe_transport=transport)

    with TestClient(app) as client:
        # Missing config returns 400 MISSING_MODEL_CONFIG.
        missing = client.post("/api/v1/settings/models/test", json={"target": "embedding"})
        assert missing.status_code == 400
        assert missing.json()["error"]["code"] == "MISSING_MODEL_CONFIG"

        # Save Ollama Embedding (empty key) + Cloud key for reuse testing.
        client.put(
            "/api/v1/settings/models",
            json={
                "embedding": {
                    "baseUrl": "http://127.0.0.1:11434/v1",
                    "apiKey": "",
                    "model": "nomic-embed-text",
                },
                "vlm": {
                    "baseUrl": "https://cloud.example/v1",
                    "apiKey": "sk-vlm-secret1234",
                    "model": "gpt-4o-mini",
                },
            },
        )

        # 1. Probe saved local Ollama Embedding -> detects 768 dims, no Auth header, no DB mutation.
        emb_local = client.post("/api/v1/settings/models/test", json={"target": "embedding"})
        assert emb_local.status_code == 200
        emb_body = emb_local.json()
        assert emb_body["ok"] is True
        assert emb_body["detectedDimensions"] == 768
        assert emb_body["upstreamStatus"] == 200
        assert captured_requests[-1]["auth"] is None
        assert "dimensions" not in captured_requests[-1]["payload"]
        # Verify side-effect-free: global.db still has dimensions=None.
        assert client.get("/api/v1/settings/models").json()["embedding"]["dimensions"] is None

        # 2. Probe unsaved cloud Embedding override with key and mismatched dimensions hint.
        emb_override = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {
                    "baseUrl": "https://cloud.example/v1",
                    "apiKey": "sk-temp-override",
                    "model": "text-embedding-3-small",
                    "dimensions": 1024,
                },
            },
        )
        assert emb_override.status_code == 200
        emb_override_body = emb_override.json()
        assert emb_override_body["ok"] is True
        assert emb_override_body["detectedDimensions"] == 1536
        assert "不一致" in emb_override_body["message"]
        assert captured_requests[-1]["auth"] == "Bearer sk-temp-override"
        assert captured_requests[-1]["payload"]["dimensions"] == 1024

        # 3. Probe VLM with model override (omitting apiKey reuses stored VLM key) + 1x1 PNG check.
        vlm_res = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "vlm",
                "config": {"model": "qwen-vl-max"},
            },
        )
        assert vlm_res.status_code == 200
        assert vlm_res.json()["ok"] is True
        vlm_req = captured_requests[-1]
        assert vlm_req["auth"] == "Bearer sk-vlm-secret1234"
        content_parts = vlm_req["payload"]["messages"][0]["content"]
        image_parts = [p for p in content_parts if p.get("type") == "image_url"]
        assert len(image_parts) == 1
        assert image_parts[0]["image_url"]["url"].startswith("data:image/png;base64,")

        # 4. Probe standard /rerank (SiliconFlow / Jina / vLLM).
        rerank_std = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "rerank",
                "config": {
                    "baseUrl": "https://silicon.example/v1",
                    "apiKey": "sk-rerank",
                    "model": "BAAI/bge-reranker-v2-m3",
                },
            },
        )
        assert rerank_std.status_code == 200
        assert rerank_std.json()["ok"] is True
        assert "documents" in captured_requests[-1]["payload"]

        # 5. Probe DashScope /text-rerank endpoint & response shape.
        rerank_dash = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "rerank",
                "config": {
                    "baseUrl": "https://dashscope.example/api/v1/services/rerank/text-rerank/text-rerank",
                    "apiKey": "sk-dash",
                    "model": "gte-rerank",
                },
            },
        )
        assert rerank_dash.status_code == 200
        assert rerank_dash.json()["ok"] is True
        assert "input" in captured_requests[-1]["payload"]

        # 6. Upstream failure cases return 200 OK with ok=False and diagnostic codes.
        auth_fail = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {
                    "baseUrl": "https://authfail.example/v1",
                    "apiKey": "bad-key",
                    "model": "emb",
                },
            },
        )
        assert auth_fail.status_code == 200
        assert auth_fail.json()["ok"] is False
        assert auth_fail.json()["errorCode"] == "UPSTREAM_AUTH_ERROR"
        assert auth_fail.json()["upstreamStatus"] == 401
        assert "Invalid API key provided" in auth_fail.json()["message"]

        timeout_res = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {"baseUrl": "https://timeout.example/v1", "model": "emb"},
            },
        )
        assert timeout_res.status_code == 200
        assert timeout_res.json()["ok"] is False
        assert timeout_res.json()["errorCode"] == "UPSTREAM_TIMEOUT"

        conn_err = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {"baseUrl": "https://down.example/v1", "model": "emb"},
            },
        )
        assert conn_err.status_code == 200
        assert conn_err.json()["ok"] is False
        assert conn_err.json()["errorCode"] == "UPSTREAM_CONNECTION_ERROR"

        bad_resp = client.post(
            "/api/v1/settings/models/test",
            json={
                "target": "embedding",
                "config": {"baseUrl": "https://badjson.example/v1", "model": "emb"},
            },
        )
        assert bad_resp.status_code == 200
        assert bad_resp.json()["ok"] is False
        assert bad_resp.json()["errorCode"] == "INVALID_RESPONSE"
