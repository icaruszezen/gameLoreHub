"""Side-effect-free connectivity and dimension probes for OpenAI-compatible models."""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from app.errors import BadRequestError
from app.schemas.settings import (
    EmbeddingProtocol,
    ModelTestRequest,
    ModelTestResponse,
    ModelTestTarget,
    RerankProtocol,
    normalize_url_origin,
)
from app.services.model_client import (
    RERANK_INSTRUCTIONS,
    build_embedding_endpoint,
    build_rerank_endpoint,
)
from app.services.settings_service import RawModelsConfig, SettingsService

logger = logging.getLogger("gamelorehub.model_probe")

# Valid 68-byte 1x1 transparent PNG used to verify real multimodal VLM/Embedding/Rerank image input.
_TINY_PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_TINY_PNG_DATA_URI = f"data:image/png;base64,{_TINY_PNG_BASE64}"

DEFAULT_PROBE_TIMEOUT = httpx.Timeout(connect=10.0, read=45.0, write=15.0, pool=10.0)


def _build_endpoint(
    base_url: str,
    default_suffix: str,
    *,
    terminal_suffixes: tuple[str, ...],
) -> str:
    cleaned = base_url.rstrip("/")
    path = urlparse(cleaned).path.rstrip("/")
    for suffix in terminal_suffixes:
        if path.endswith(suffix):
            return cleaned
    return f"{cleaned}{default_suffix}"


def _extract_upstream_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
        return text[:300] if text else f"HTTP {response.status_code}"

    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("msg") or err.get("detail")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()[:300]
        elif isinstance(err, str) and err.strip():
            return err.strip()[:300]

        for key in ("message", "detail", "msg"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:300]

    text = response.text.strip()
    return text[:300] if text else f"HTTP {response.status_code}"


def _classify_http_error(status_code: int) -> str:
    if status_code in (401, 403):
        return "UPSTREAM_AUTH_ERROR"
    if status_code == 404:
        return "UPSTREAM_NOT_FOUND"
    if status_code == 429:
        return "UPSTREAM_RATE_LIMITED"
    if status_code >= 500:
        return "UPSTREAM_SERVER_ERROR"
    return "UPSTREAM_HTTP_ERROR"


class ModelProbeService:
    """Tests connectivity for Embedding, VLM, and Rerank endpoints without mutating settings."""

    def __init__(
        self,
        settings_service: SettingsService,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout = DEFAULT_PROBE_TIMEOUT,
    ) -> None:
        self._settings_service = settings_service
        self._transport = transport
        self._timeout = timeout

    async def test_model(self, request: ModelTestRequest) -> ModelTestResponse:
        """Merge optional unsaved config with stored settings and run the target probe."""
        raw = await self._settings_service.get_raw_models_config()
        base_url, api_key, model, dimensions, protocol = self._resolve_effective_config(
            request=request,
            raw=raw,
        )

        if not base_url:
            raise BadRequestError(
                f"请先填写 {request.target} 模型的 baseUrl",
                code="MISSING_MODEL_CONFIG",
                details={"target": request.target, "field": "baseUrl"},
            )
        if not model:
            raise BadRequestError(
                f"请先填写 {request.target} 模型的 model 名称",
                code="MISSING_MODEL_CONFIG",
                details={"target": request.target, "field": "model"},
            )

        if request.target == "embedding":
            emb_proto: EmbeddingProtocol = (
                "vllm_multimodal" if protocol == "vllm_multimodal" else "openai_compatible"
            )
            return await self._probe_embedding(
                base_url=base_url,
                api_key=api_key,
                model=model,
                requested_dimensions=dimensions,
                protocol=emb_proto,
            )
        if request.target == "vlm":
            return await self._probe_vlm(
                base_url=base_url,
                api_key=api_key,
                model=model,
            )
        rerank_proto: RerankProtocol = (
            "vllm_multimodal" if protocol == "vllm_multimodal" else "standard"
        )
        return await self._probe_rerank(
            base_url=base_url,
            api_key=api_key,
            model=model,
            protocol=rerank_proto,
        )

    @staticmethod
    def _resolve_effective_config(
        *,
        request: ModelTestRequest,
        raw: RawModelsConfig,
    ) -> tuple[str, str, str, int | None, str | None]:
        if request.target == "embedding":
            base_url = raw.embedding.base_url
            api_key = raw.embedding.api_key
            model = raw.embedding.model
            dimensions = raw.embedding.dimensions
            protocol: str | None = raw.embedding.protocol
        elif request.target == "vlm":
            base_url = raw.vlm.base_url
            api_key = raw.vlm.api_key
            model = raw.vlm.model
            dimensions = None
            protocol = None
        else:
            base_url = raw.rerank.base_url
            api_key = raw.rerank.api_key
            model = raw.rerank.model
            dimensions = None
            protocol = raw.rerank.protocol

        stored_base_url = base_url
        override = request.config
        if override is not None:
            if override.baseUrl is not None:
                base_url = override.baseUrl
            if override.apiKey is not None:
                api_key = override.apiKey
            elif override.baseUrl is not None:
                # Never forward stored plaintext API keys to a different host/port/scheme.
                if normalize_url_origin(override.baseUrl) != normalize_url_origin(
                    stored_base_url
                ):
                    api_key = ""
            if override.model is not None:
                model = override.model
            if override.protocol is not None:
                protocol = override.protocol
            if request.target == "embedding" and "dimensions" in override.model_fields_set:
                dimensions = override.dimensions

        return base_url, api_key, model, dimensions, protocol

    def _build_headers(self, api_key: str) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    async def _post_json(
        self,
        *,
        target: ModelTestTarget,
        endpoint: str,
        model: str,
        api_key: str,
        body: dict[str, Any],
    ) -> tuple[httpx.Response | None, ModelTestResponse | None, int]:
        started = time.perf_counter()
        headers = self._build_headers(api_key)
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.post(endpoint, headers=headers, json=body)
        except httpx.TimeoutException:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.warning("Model probe timeout: target=%s endpoint=%s", target, endpoint)
            return (
                None,
                ModelTestResponse(
                    target=target,
                    ok=False,
                    latencyMs=elapsed_ms,
                    message="请求上游模型服务超时，请检查接口地址、网络连通性或模型加载状态",
                    model=model,
                    endpoint=endpoint,
                    errorCode="UPSTREAM_TIMEOUT",
                ),
                elapsed_ms,
            )
        except httpx.HTTPError as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.warning(
                "Model probe connection error: target=%s endpoint=%s err=%s",
                target,
                endpoint,
                exc,
            )
            return (
                None,
                ModelTestResponse(
                    target=target,
                    ok=False,
                    latencyMs=elapsed_ms,
                    message=f"无法连接到上游模型服务：{exc}",
                    model=model,
                    endpoint=endpoint,
                    errorCode="UPSTREAM_CONNECTION_ERROR",
                ),
                elapsed_ms,
            )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            detail = _extract_upstream_error_detail(response)
            return (
                None,
                ModelTestResponse(
                    target=target,
                    ok=False,
                    latencyMs=elapsed_ms,
                    message=f"上游服务返回 HTTP {response.status_code}：{detail}",
                    model=model,
                    endpoint=endpoint,
                    upstreamStatus=response.status_code,
                    errorCode=_classify_http_error(response.status_code),
                ),
                elapsed_ms,
            )
        return response, None, elapsed_ms

    async def _probe_embedding(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        requested_dimensions: int | None,
        protocol: EmbeddingProtocol,
    ) -> ModelTestResponse:
        endpoint = build_embedding_endpoint(base_url, protocol=protocol)
        if protocol == "vllm_multimodal":
            body: dict[str, Any] = {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": _TINY_PNG_DATA_URI}},
                            {
                                "type": "text",
                                "text": "GameLoreHub multimodal embedding connectivity check",
                            },
                        ],
                    }
                ],
                "encoding_format": "float",
            }
        else:
            body = {
                "model": model,
                "input": "GameLoreHub embedding connectivity check",
            }
        if requested_dimensions is not None:
            body["dimensions"] = requested_dimensions

        response, failure, elapsed_ms = await self._post_json(
            target="embedding",
            endpoint=endpoint,
            model=model,
            api_key=api_key,
            body=body,
        )
        if failure is not None or response is None:
            return failure  # type: ignore[return-value]

        try:
            payload = response.json()
        except ValueError:
            return ModelTestResponse(
                target="embedding",
                ok=False,
                latencyMs=elapsed_ms,
                message="上游响应不是合法的 JSON 格式",
                model=model,
                endpoint=endpoint,
                upstreamStatus=response.status_code,
                errorCode="INVALID_RESPONSE",
            )

        embedding_vector = self._extract_embedding_vector(payload)
        if embedding_vector is None:
            return ModelTestResponse(
                target="embedding",
                ok=False,
                latencyMs=elapsed_ms,
                message="上游返回成功，但未解析到有效的 data[0].embedding 向量数组",
                model=model,
                endpoint=endpoint,
                upstreamStatus=response.status_code,
                errorCode="INVALID_RESPONSE",
            )

        detected_dim = len(embedding_vector)
        prefix = (
            "多模态 Embedding 连接成功（messages 图文协议通过）"
            if protocol == "vllm_multimodal"
            else "连接成功"
        )
        if requested_dimensions is not None and detected_dim != requested_dimensions:
            msg = (
                f"{prefix}，实测向量维度为 {detected_dim}"
                f"（与手动填写的 {requested_dimensions} 不一致，建议以实测维度为准）"
            )
        else:
            msg = f"{prefix}，探测到 Embedding 向量维度为 {detected_dim}"

        return ModelTestResponse(
            target="embedding",
            ok=True,
            latencyMs=elapsed_ms,
            message=msg,
            model=model,
            endpoint=endpoint,
            detectedDimensions=detected_dim,
            upstreamStatus=response.status_code,
        )

    @staticmethod
    def _extract_embedding_vector(payload: Any) -> list[float] | None:
        if not isinstance(payload, dict):
            return None
        data = payload.get("data")
        if not isinstance(data, list) or not data:
            return None
        first = data[0]
        if not isinstance(first, dict):
            return None
        vector = first.get("embedding")
        if not isinstance(vector, list) or not vector:
            return None
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vector):
            return None
        return [float(v) for v in vector]

    async def _probe_vlm(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
    ) -> ModelTestResponse:
        endpoint = _build_endpoint(
            base_url,
            "/chat/completions",
            terminal_suffixes=("/chat/completions",),
        )
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Reply OK."},
                        {"type": "image_url", "image_url": {"url": _TINY_PNG_DATA_URI}},
                    ],
                }
            ],
            "max_tokens": 16,
            "temperature": 0,
        }

        response, failure, elapsed_ms = await self._post_json(
            target="vlm",
            endpoint=endpoint,
            model=model,
            api_key=api_key,
            body=body,
        )
        if failure is not None or response is None:
            return failure  # type: ignore[return-value]

        try:
            payload = response.json()
        except ValueError:
            return ModelTestResponse(
                target="vlm",
                ok=False,
                latencyMs=elapsed_ms,
                message="上游响应不是合法的 JSON 格式",
                model=model,
                endpoint=endpoint,
                upstreamStatus=response.status_code,
                errorCode="INVALID_RESPONSE",
            )

        if not self._is_valid_vlm_response(payload):
            return ModelTestResponse(
                target="vlm",
                ok=False,
                latencyMs=elapsed_ms,
                message="上游返回成功，但未包含有效的 choices[0].message 对话内容",
                model=model,
                endpoint=endpoint,
                upstreamStatus=response.status_code,
                errorCode="INVALID_RESPONSE",
            )

        return ModelTestResponse(
            target="vlm",
            ok=True,
            latencyMs=elapsed_ms,
            message="VLM 多模态图片探测通过，可正常接收图像输入",
            model=model,
            endpoint=endpoint,
            upstreamStatus=response.status_code,
        )

    @staticmethod
    def _is_valid_vlm_response(payload: Any) -> bool:
        if not isinstance(payload, dict):
            return False
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return False
        first = choices[0]
        return isinstance(first, dict) and isinstance(first.get("message"), dict)

    async def _probe_rerank(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        protocol: RerankProtocol,
    ) -> ModelTestResponse:
        endpoint = build_rerank_endpoint(base_url)
        query = "主角在古城废墟战斗"
        if protocol == "vllm_multimodal":
            body: dict[str, Any] = {
                "model": model,
                "query": query,
                "documents": [
                    {
                        "content": [
                            {"type": "image_url", "image_url": {"url": _TINY_PNG_DATA_URI}},
                            {"type": "text", "text": "主角手持长剑站在古城废墟前准备迎战"},
                        ]
                    },
                    "今天的天气非常晴朗适合散步",
                ],
                "top_n": 2,
                "return_documents": False,
                "chat_template_kwargs": {"instruction": RERANK_INSTRUCTIONS["assets"]},
            }
        elif urlparse(endpoint).path.rstrip("/").endswith("/text-rerank"):
            documents = [
                "主角手持长剑站在古城废墟前准备迎战",
                "今天的天气非常晴朗适合散步",
            ]
            body = {
                "model": model,
                "input": {"query": query, "documents": documents},
                "parameters": {"top_n": 2},
            }
        else:
            documents = [
                "主角手持长剑站在古城废墟前准备迎战",
                "今天的天气非常晴朗适合散步",
            ]
            body = {
                "model": model,
                "query": query,
                "documents": documents,
                "top_n": 2,
                "return_documents": False,
            }

        response, failure, elapsed_ms = await self._post_json(
            target="rerank",
            endpoint=endpoint,
            model=model,
            api_key=api_key,
            body=body,
        )
        if failure is not None or response is None:
            return failure  # type: ignore[return-value]

        try:
            payload = response.json()
        except ValueError:
            return ModelTestResponse(
                target="rerank",
                ok=False,
                latencyMs=elapsed_ms,
                message="上游响应不是合法的 JSON 格式",
                model=model,
                endpoint=endpoint,
                upstreamStatus=response.status_code,
                errorCode="INVALID_RESPONSE",
            )

        results = self._extract_rerank_results(payload)
        if results is None:
            return ModelTestResponse(
                target="rerank",
                ok=False,
                latencyMs=elapsed_ms,
                message="上游返回成功，但未解析到有效的 Rerank 排序结果列表",
                model=model,
                endpoint=endpoint,
                upstreamStatus=response.status_code,
                errorCode="INVALID_RESPONSE",
            )

        msg = (
            f"多模态 Rerank 服务探测通过（支持图文重排），返回 {len(results)} 条重排结果"
            if protocol == "vllm_multimodal"
            else f"Rerank 服务探测通过，返回 {len(results)} 条重排结果"
        )
        return ModelTestResponse(
            target="rerank",
            ok=True,
            latencyMs=elapsed_ms,
            message=msg,
            model=model,
            endpoint=endpoint,
            upstreamStatus=response.status_code,
        )

    @staticmethod
    def _extract_rerank_results(payload: Any) -> list[dict[str, Any]] | None:
        if not isinstance(payload, dict):
            return None
        candidates: Any = payload.get("results")
        if candidates is None and isinstance(payload.get("output"), dict):
            candidates = payload["output"].get("results")
        if candidates is None:
            candidates = payload.get("data")
        if not isinstance(candidates, list) or not candidates:
            return None
        for item in candidates:
            if not isinstance(item, dict):
                return None
            if "index" not in item:
                return None
            if "relevance_score" not in item and "score" not in item:
                return None
        return candidates
