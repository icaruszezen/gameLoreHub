"""OpenAI-compatible Embedding and VLM inference clients for RAG and visual tagging."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from app.errors import AppError, BadRequestError
from app.schemas.settings import EmbeddingProtocol
from app.services.image_processing import encode_image_data_uri
from app.services.settings_service import (
    RawEmbeddingConfig,
    RawRerankConfig,
    RawVlmConfig,
    SettingsService,
)

logger = logging.getLogger("gamelorehub.model_client")

DEFAULT_EMBEDDING_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)
DEFAULT_VLM_TIMEOUT = httpx.Timeout(connect=10.0, read=90.0, write=30.0, pool=10.0)
DEFAULT_RERANK_TIMEOUT = httpx.Timeout(connect=10.0, read=90.0, write=30.0, pool=10.0)

EmbeddingTask = Literal["lore", "assets", "general"]
RerankTask = Literal["lore", "assets"]

MAX_MULTIMODAL_EMBEDDING_IMAGES = 4
MAX_MULTIMODAL_RERANK_DOC_CHARS = 3000
MAX_MULTIMODAL_RERANK_ASSET_TEXT_CHARS = 1500

EMBEDDING_QUERY_INSTRUCTIONS: dict[EmbeddingTask, str] = {
    "lore": (
        "Given a search query about a game's worldview, characters, or storyline, "
        "retrieve relevant lore documents."
    ),
    "assets": (
        "Given a search query describing game characters, scenes, props, or visual details, "
        "retrieve relevant reference images and captions."
    ),
    "general": (
        "Given a Chinese or English search query, retrieve relevant game lore documents "
        "or visual reference images."
    ),
}

RERANK_INSTRUCTIONS: dict[RerankTask, str] = {
    "lore": (
        "Given a search query about a game's worldview, characters, or storyline, "
        "retrieve the most relevant lore passages that directly answer it."
    ),
    "assets": (
        "Given a search query describing game characters, scenes, props, or visual details, "
        "retrieve the most relevant reference images and descriptions."
    ),
}

MAX_CAPTION_LENGTH = 4000
MAX_VLM_SUGGESTED_TAGS = 8
MAX_VLM_TAG_LENGTH = 24

_JSON_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)

ASSET_ROLE_ZH_LABELS: dict[str, str] = {
    "default_portrait": "默认立绘",
    "three_view": "三视图",
    "battle_damaged": "战损差分",
    "expression": "表情差分",
    "scene_ref": "场景参考",
    "prop_ref": "道具参考",
    "cg_screenshot": "剧情 CG / 截图",
    "other": "其他素材",
}

ENTITY_TYPE_ZH_LABELS: dict[str, str] = {
    "character": "角色",
    "scene": "场景",
    "prop": "道具",
    "faction": "势力",
    "concept": "世界观概念",
}

VLM_SYSTEM_PROMPT = """你是面向游戏世界观整理与二创分镜素材库的专业视觉标注助手。
请严格基于图片中实际可见的画面内容，用清晰、客观、具象的简体中文进行视觉描述与标签提炼。
重点覆盖以下维度（画面中实际出现的内容才描述，切勿臆测画面外信息）：
1. 画风与呈现形式（如二次元赛璐璐立绘、厚涂原画、3D 实时截图、水墨国风、像素风等）
2. 人物外观与状态（人数、发色发型、瞳色、服饰款式与配色、显著配饰/武器、表情与动作姿态）
3. 场景环境与氛围（室内外地点、建筑或自然地貌、天气、时间段、主色调与光影方向）
4. 构图景别与关键物件（特写/半身/全身/远景、视角、画面核心道具或特效元素）

请仅返回一个合法的 JSON 对象，不要附加 Markdown 代码块或任何额外解释，格式严格如下：
{"caption": "80到240字连贯自然的中文画面视觉描述", "tags": ["3到6个2到8字的中文检索关键词"]}"""


class ModelNotConfiguredError(BadRequestError):
    """Raised when a required model endpoint (Embedding or VLM) is not configured."""

    def __init__(self, target: str, message: str) -> None:
        code = f"{target.upper()}_NOT_CONFIGURED"
        super().__init__(message, code=code, details={"target": target})


class UpstreamModelError(AppError):
    """Raised when an upstream OpenAI-compatible model endpoint fails or returns invalid data."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "UPSTREAM_MODEL_ERROR",
        status_code: int = 502,
        details: Any = None,
    ) -> None:
        super().__init__(
            code=code,
            message=message,
            status_code=status_code,
            details=details,
        )


@dataclass(frozen=True, slots=True)
class EmbeddingBatchResult:
    """Validated embedding vectors returned by an OpenAI-compatible or vLLM /embeddings call."""

    vectors: list[list[float]]
    dimension: int
    model: str
    configured_dimensions: int | None
    protocol: EmbeddingProtocol = "openai_compatible"


@dataclass(frozen=True, slots=True)
class MultimodalEmbeddingItem:
    """Single text, image, or image+text unit submitted to the Embedding model."""

    text: str | None = None
    image_data_uris: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MultimodalRerankDocument:
    """Single text or image+text candidate document submitted to a multimodal Rerank model."""

    text: str | None = None
    image_data_uri: str | None = None


@dataclass(frozen=True, slots=True)
class VlmEntityHint:
    """Optional weak context for an already-bound entity when captioning an asset."""

    name: str
    entity_type: str
    asset_role: str
    aliases: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True, slots=True)
class VlmCaptionResult:
    """Parsed visual caption and optional suggested tags returned by a VLM."""

    caption: str
    suggested_tags: list[str]
    structured: bool
    model: str


@dataclass(frozen=True, slots=True)
class RerankResultItem:
    """Single reranked candidate index and relevance score."""

    index: int
    score: float


@dataclass(frozen=True, slots=True)
class RerankBatchResult:
    """Validated rerank scores returned by a compatible /rerank or /text-rerank endpoint."""

    results: list[RerankResultItem]
    model: str


def build_model_endpoint(
    base_url: str,
    default_suffix: str,
    *,
    terminal_suffixes: tuple[str, ...],
) -> str:
    """Build a normalized OpenAI-compatible API endpoint URL."""
    cleaned = base_url.rstrip("/")
    path = urlparse(cleaned).path.rstrip("/")
    for suffix in terminal_suffixes:
        if path.endswith(suffix):
            return cleaned
    return f"{cleaned}{default_suffix}"


def build_embedding_endpoint(
    base_url: str,
    *,
    protocol: EmbeddingProtocol = "openai_compatible",
) -> str:
    """Build the Embedding endpoint URL, supporting root http://host:port for vLLM multimodal."""
    cleaned = base_url.rstrip("/")
    path = urlparse(cleaned).path.rstrip("/")
    if path.endswith("/embeddings"):
        return cleaned
    if protocol == "vllm_multimodal" and not path:
        return f"{cleaned}/v1/embeddings"
    return f"{cleaned}/embeddings"


def build_rerank_endpoint(base_url: str) -> str:
    """Build the Rerank endpoint URL supporting /rerank, /v1/rerank, and DashScope /text-rerank."""
    return build_model_endpoint(
        base_url,
        "/rerank",
        terminal_suffixes=("/rerank", "/text-rerank"),
    )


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


def _build_headers(api_key: str) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _extract_chat_message_text(payload: Any) -> str:
    """Extract plain text from OpenAI-compatible choices[0].message.content."""
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return "\n".join(parts).strip()
    return ""


def _clean_suggested_tags(raw_tags: Any) -> list[str]:
    items: list[str] = []
    if isinstance(raw_tags, list):
        for elem in raw_tags:
            if isinstance(elem, str):
                items.append(elem)
    elif isinstance(raw_tags, str):
        for part in re.split(r"[,，、;/|\n]+", raw_tags):
            if part.strip():
                items.append(part)

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in items:
        tag = raw.strip().lstrip("#").strip()
        if not tag or len(tag) > MAX_VLM_TAG_LENGTH:
            continue
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(tag)
        if len(cleaned) >= MAX_VLM_SUGGESTED_TAGS:
            break
    return cleaned


def _try_parse_json_object(text: str) -> dict[str, Any] | None:
    candidate = text.strip()
    if not candidate:
        return None

    fence_match = _JSON_FENCE_RE.match(candidate)
    if fence_match:
        candidate = fence_match.group(1).strip()

    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = candidate.find("{")
    end = candidate.rfind("}")
    if start != -1 and end > start:
        snippet = candidate[start : end + 1]
        try:
            parsed = json.loads(snippet)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    return None


def parse_vlm_output(raw_text: str, *, model: str) -> VlmCaptionResult:
    """Parse structured JSON {caption, tags} from VLM output with plain-text fallback."""
    cleaned_raw = raw_text.strip()
    if not cleaned_raw:
        raise UpstreamModelError(
            "VLM 返回了空的画面描述内容",
            code="INVALID_MODEL_RESPONSE",
            details={"model": model},
        )

    parsed_obj = _try_parse_json_object(cleaned_raw)
    if parsed_obj is not None:
        raw_caption: Any = (
            parsed_obj.get("caption")
            or parsed_obj.get("description")
            or parsed_obj.get("summary")
        )
        if isinstance(raw_caption, str) and raw_caption.strip():
            caption = raw_caption.strip()[:MAX_CAPTION_LENGTH]
            suggested_tags = _clean_suggested_tags(parsed_obj.get("tags"))
            return VlmCaptionResult(
                caption=caption,
                suggested_tags=suggested_tags,
                structured=True,
                model=model,
            )

    # Graceful fallback for models that ignore JSON formatting instructions.
    fence_match = _JSON_FENCE_RE.match(cleaned_raw)
    fallback_text = fence_match.group(1).strip() if fence_match else cleaned_raw
    fallback_text = fallback_text[:MAX_CAPTION_LENGTH].strip()
    if not fallback_text:
        raise UpstreamModelError(
            "VLM 返回了空的画面描述内容",
            code="INVALID_MODEL_RESPONSE",
            details={"model": model},
        )

    return VlmCaptionResult(
        caption=fallback_text,
        suggested_tags=[],
        structured=False,
        model=model,
    )


def build_vlm_user_prompt(
    *,
    game_name: str = "",
    art_style_anchor: str = "",
    bound_entities: list[VlmEntityHint] | None = None,
) -> str:
    """Build the user prompt with optional weak reference hints (never overriding visual truth)."""
    lines = ["请分析这张游戏视觉素材，按要求返回 JSON（包含 caption 和 tags）。"]

    context_lines: list[str] = []
    if game_name.strip():
        context_lines.append(f"- 所属游戏：{game_name.strip()}")
    if art_style_anchor.strip():
        context_lines.append(f"- 游戏画风锚点：{art_style_anchor.strip()[:300]}")
    if bound_entities:
        entity_parts: list[str] = []
        for hint in bound_entities[:8]:
            type_label = ENTITY_TYPE_ZH_LABELS.get(hint.entity_type, hint.entity_type)
            role_label = ASSET_ROLE_ZH_LABELS.get(hint.asset_role, hint.asset_role)
            part = f"{hint.name}（{type_label} / {role_label}）"
            if hint.note.strip():
                part += f"[{hint.note.strip()[:60]}]"
            entity_parts.append(part)
        if entity_parts:
            context_lines.append(f"- 已关联实体参考：{'、'.join(entity_parts)}")

    if context_lines:
        lines.append("")
        lines.append(
            "以下背景信息仅作名词与画风弱参考，请严格依据画面实际可见内容进行客观描述，切勿脑补画面中未出现的元素："
        )
        lines.extend(context_lines)

    return "\n".join(lines)


class ModelClientService:
    """Runtime OpenAI-compatible client for Embedding generation and VLM image captioning."""

    def __init__(
        self,
        settings_service: SettingsService,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        embedding_timeout: httpx.Timeout = DEFAULT_EMBEDDING_TIMEOUT,
        vlm_timeout: httpx.Timeout = DEFAULT_VLM_TIMEOUT,
        rerank_timeout: httpx.Timeout = DEFAULT_RERANK_TIMEOUT,
    ) -> None:
        self._settings_service = settings_service
        self._transport = transport
        self._embedding_timeout = embedding_timeout
        self._vlm_timeout = vlm_timeout
        self._rerank_timeout = rerank_timeout
        self._shared_client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()
        self._rerank_cond = asyncio.Condition()
        self._rerank_in_flight = 0

    async def _get_shared_client(self) -> httpx.AsyncClient:
        """Return a process-wide keep-alive httpx client (with redirects disabled)."""
        if self._shared_client is not None and not self._shared_client.is_closed:
            return self._shared_client
        async with self._client_lock:
            if self._shared_client is None or self._shared_client.is_closed:
                self._shared_client = httpx.AsyncClient(
                    follow_redirects=False,
                    limits=httpx.Limits(
                        max_connections=32,
                        max_keepalive_connections=16,
                    ),
                )
            return self._shared_client

    async def aclose(self) -> None:
        """Close the shared upstream HTTP connection pool on FastAPI shutdown."""
        async with self._client_lock:
            client = self._shared_client
            self._shared_client = None
        if client is not None and not client.is_closed:
            await client.aclose()

    @asynccontextmanager
    async def _rerank_slot(self, concurrency: int) -> AsyncIterator[None]:
        """Serialize burst Rerank calls dynamically up to cfg.concurrency."""
        limit = max(1, min(16, concurrency))
        async with self._rerank_cond:
            while self._rerank_in_flight >= limit:
                await self._rerank_cond.wait()
            self._rerank_in_flight += 1
        try:
            yield
        finally:
            async with self._rerank_cond:
                if self._rerank_in_flight > 0:
                    self._rerank_in_flight -= 1
                self._rerank_cond.notify_all()

    async def get_embedding_config(self) -> RawEmbeddingConfig:
        """Return validated Embedding configuration or raise EMBEDDING_NOT_CONFIGURED."""
        raw = await self._settings_service.get_raw_models_config()
        cfg = raw.embedding
        if not cfg.base_url.strip() or not cfg.model.strip():
            raise ModelNotConfiguredError(
                "embedding",
                "尚未配置 Embedding 向量模型，请先前往「模型与系统设置」完成配置并保存",
            )
        return cfg

    async def get_vlm_config(self) -> RawVlmConfig:
        """Return validated VLM configuration or raise VLM_NOT_CONFIGURED."""
        raw = await self._settings_service.get_raw_models_config()
        cfg = raw.vlm
        if not cfg.base_url.strip() or not cfg.model.strip():
            raise ModelNotConfiguredError(
                "vlm",
                "尚未配置 VLM 视觉理解模型，请先前往「模型与系统设置」完成配置并保存",
            )
        return cfg

    async def get_rerank_config(self) -> RawRerankConfig:
        """Return validated Rerank endpoint configuration or raise RERANK_NOT_CONFIGURED."""
        raw = await self._settings_service.get_raw_models_config()
        cfg = raw.rerank
        if not cfg.base_url.strip() or not cfg.model.strip():
            raise ModelNotConfiguredError(
                "rerank",
                "尚未配置 Rerank 重排模型地址或名称，请先前往「模型与系统设置」完成配置并保存",
            )
        return cfg

    async def rerank_documents(
        self,
        *,
        query: str,
        documents: list[str],
        top_n: int,
        task: RerankTask = "lore",
    ) -> RerankBatchResult:
        """Rerank text candidate documents via standard /rerank, DashScope /text-rerank, or vLLM."""
        cleaned_query = query.strip()
        if not cleaned_query:
            raise BadRequestError("Rerank 查询文本不能为空", code="EMPTY_RERANK_QUERY")
        if not documents:
            return RerankBatchResult(results=[], model="")

        cfg = await self.get_rerank_config()
        endpoint = build_rerank_endpoint(cfg.base_url)
        effective_top_n = max(1, min(top_n, len(documents)))

        if urlparse(endpoint).path.rstrip("/").endswith("/text-rerank"):
            body: dict[str, Any] = {
                "model": cfg.model,
                "input": {
                    "query": cleaned_query,
                    "documents": documents,
                },
                "parameters": {
                    "top_n": effective_top_n,
                },
            }
        else:
            prepared_docs = (
                [doc[:MAX_MULTIMODAL_RERANK_DOC_CHARS] for doc in documents]
                if cfg.protocol == "vllm_multimodal"
                else documents
            )
            body = {
                "model": cfg.model,
                "query": cleaned_query,
                "documents": prepared_docs,
                "top_n": effective_top_n,
                "return_documents": False,
            }
            if cfg.protocol == "vllm_multimodal":
                body["chat_template_kwargs"] = {"instruction": RERANK_INSTRUCTIONS[task]}

        async with self._rerank_slot(cfg.concurrency):
            response = await self._post_json(
                target="rerank",
                endpoint=endpoint,
                api_key=cfg.api_key,
                body=body,
                timeout=self._rerank_timeout,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamModelError(
                "Rerank 上游响应不是合法的 JSON 格式",
                code="INVALID_MODEL_RESPONSE",
                details={"endpoint": endpoint, "model": cfg.model},
            ) from exc

        items = self._extract_rerank_results(payload, document_count=len(documents))
        return RerankBatchResult(results=items[:effective_top_n], model=cfg.model)

    async def rerank_multimodal_documents(
        self,
        *,
        query: str,
        documents: list[MultimodalRerankDocument],
        top_n: int,
        task: RerankTask = "assets",
    ) -> RerankBatchResult:
        """Rerank image+text multimodal candidates via vLLM Qwen3-VL-Reranker /rerank."""
        cleaned_query = query.strip()
        if not cleaned_query:
            raise BadRequestError("Rerank 查询文本不能为空", code="EMPTY_RERANK_QUERY")
        if not documents:
            return RerankBatchResult(results=[], model="")

        cfg = await self.get_rerank_config()
        if cfg.protocol != "vllm_multimodal":
            raise BadRequestError(
                "当前 Rerank 协议为纯文本标准模式，不支持多模态图文精排",
                code="RERANK_PROTOCOL_NOT_MULTIMODAL",
            )

        endpoint = build_rerank_endpoint(cfg.base_url)
        effective_top_n = max(1, min(top_n, len(documents)))

        encoded_docs: list[str | dict[str, Any]] = []
        for doc in documents:
            cleaned_text = (
                doc.text.strip()[:MAX_MULTIMODAL_RERANK_ASSET_TEXT_CHARS]
                if doc.text and doc.text.strip()
                else ""
            )
            if doc.image_data_uri:
                content: list[dict[str, Any]] = [
                    {"type": "image_url", "image_url": {"url": doc.image_data_uri}}
                ]
                if cleaned_text:
                    content.append({"type": "text", "text": cleaned_text})
                encoded_docs.append({"content": content})
            elif cleaned_text:
                encoded_docs.append(cleaned_text)
            else:
                encoded_docs.append(" ")

        body: dict[str, Any] = {
            "model": cfg.model,
            "query": cleaned_query,
            "documents": encoded_docs,
            "top_n": effective_top_n,
            "return_documents": False,
            "chat_template_kwargs": {"instruction": RERANK_INSTRUCTIONS[task]},
        }

        async with self._rerank_slot(cfg.concurrency):
            response = await self._post_json(
                target="rerank",
                endpoint=endpoint,
                api_key=cfg.api_key,
                body=body,
                timeout=self._rerank_timeout,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamModelError(
                "Rerank 上游响应不是合法的 JSON 格式",
                code="INVALID_MODEL_RESPONSE",
                details={"endpoint": endpoint, "model": cfg.model},
            ) from exc

        items = self._extract_rerank_results(payload, document_count=len(documents))
        return RerankBatchResult(results=items[:effective_top_n], model=cfg.model)

    async def embed_items(
        self,
        items: list[MultimodalEmbeddingItem],
        *,
        is_query: bool = False,
        task: EmbeddingTask = "general",
    ) -> EmbeddingBatchResult:
        """Generate embedding vectors via OpenAI /embeddings or vLLM multimodal messages."""
        if not items:
            raise BadRequestError("向量化输入不能为空", code="EMPTY_EMBEDDING_INPUT")

        cfg = await self.get_embedding_config()
        endpoint = build_embedding_endpoint(cfg.base_url, protocol=cfg.protocol)

        if cfg.protocol == "vllm_multimodal":
            return await self._embed_items_vllm_multimodal(
                cfg=cfg,
                endpoint=endpoint,
                items=items,
                is_query=is_query,
                task=task,
            )

        cleaned_texts: list[str] = []
        for item in items:
            cleaned = (item.text or "").strip()
            if not cleaned:
                raise BadRequestError(
                    "当前 Embedding 协议为纯文本模式，向量化输入中包含空文本",
                    code="EMPTY_EMBEDDING_INPUT",
                )
            cleaned_texts.append(cleaned)

        body: dict[str, Any] = {
            "model": cfg.model,
            "input": cleaned_texts if len(cleaned_texts) > 1 else cleaned_texts[0],
        }
        if cfg.dimensions is not None:
            body["dimensions"] = cfg.dimensions

        response = await self._post_json(
            target="embedding",
            endpoint=endpoint,
            api_key=cfg.api_key,
            body=body,
            timeout=self._embedding_timeout,
        )

        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamModelError(
                "Embedding 上游响应不是合法的 JSON 格式",
                code="INVALID_MODEL_RESPONSE",
                details={"endpoint": endpoint, "model": cfg.model},
            ) from exc

        vectors = self._extract_embedding_vectors(payload, expected_count=len(cleaned_texts))
        dimension = len(vectors[0])
        return EmbeddingBatchResult(
            vectors=vectors,
            dimension=dimension,
            model=cfg.model,
            configured_dimensions=cfg.dimensions,
            protocol=cfg.protocol,
        )

    async def _embed_items_vllm_multimodal(
        self,
        *,
        cfg: RawEmbeddingConfig,
        endpoint: str,
        items: list[MultimodalEmbeddingItem],
        is_query: bool,
        task: EmbeddingTask,
    ) -> EmbeddingBatchResult:
        """Dispatch single-item `messages` embedding requests concurrently for vLLM batching."""
        instruction = EMBEDDING_QUERY_INSTRUCTIONS[task]
        payloads: list[dict[str, Any]] = []
        for item in items:
            content: list[dict[str, Any]] = []
            for uri in item.image_data_uris[:MAX_MULTIMODAL_EMBEDDING_IMAGES]:
                cleaned_uri = uri.strip()
                if cleaned_uri:
                    content.append({"type": "image_url", "image_url": {"url": cleaned_uri}})
            cleaned_text = (item.text or "").strip()
            if cleaned_text:
                final_text = (
                    f"Instruct: {instruction}\nQuery: {cleaned_text}"
                    if is_query
                    else cleaned_text
                )
                content.append({"type": "text", "text": final_text})
            if not content:
                raise BadRequestError(
                    "多模态向量化输入不能为空（文本与图片不可同时为空）",
                    code="EMPTY_EMBEDDING_INPUT",
                )
            body: dict[str, Any] = {
                "model": cfg.model,
                "messages": [{"role": "user", "content": content}],
                "encoding_format": "float",
            }
            if cfg.dimensions is not None:
                body["dimensions"] = cfg.dimensions
            payloads.append(body)

        concurrency = max(1, min(16, cfg.concurrency))
        semaphore = asyncio.Semaphore(concurrency)
        headers = _build_headers(cfg.api_key)

        async def _dispatch_all(client: httpx.AsyncClient) -> list[list[float]]:
            async def _call_one(body: dict[str, Any]) -> list[float]:
                async with semaphore:
                    response = await self._post_json_with_client(
                        client=client,
                        target="embedding",
                        endpoint=endpoint,
                        headers=headers,
                        body=body,
                        timeout=self._embedding_timeout,
                    )
                try:
                    resp_payload = response.json()
                except ValueError as exc:
                    raise UpstreamModelError(
                        "Embedding 上游响应不是合法的 JSON 格式",
                        code="INVALID_MODEL_RESPONSE",
                        details={"endpoint": endpoint, "model": cfg.model},
                    ) from exc
                vecs = self._extract_embedding_vectors(resp_payload, expected_count=1)
                return vecs[0]

            return list(await asyncio.gather(*(_call_one(p) for p in payloads)))

        if self._transport is not None:
            limits = httpx.Limits(
                max_connections=max(16, concurrency + 4),
                max_keepalive_connections=max(16, concurrency),
            )
            async with httpx.AsyncClient(
                timeout=self._embedding_timeout,
                transport=self._transport,
                follow_redirects=False,
                limits=limits,
            ) as client:
                vectors = await _dispatch_all(client)
        else:
            client = await self._get_shared_client()
            vectors = await _dispatch_all(client)

        expected_dim = len(vectors[0])
        for vec in vectors[1:]:
            if len(vec) != expected_dim:
                raise UpstreamModelError(
                    f"同批次返回的 Embedding 向量维度不一致（{expected_dim} vs {len(vec)}）",
                    code="INVALID_MODEL_RESPONSE",
                )

        return EmbeddingBatchResult(
            vectors=vectors,
            dimension=expected_dim,
            model=cfg.model,
            configured_dimensions=cfg.dimensions,
            protocol=cfg.protocol,
        )

    async def embed_texts(
        self,
        texts: list[str],
        *,
        is_query: bool = False,
        task: EmbeddingTask = "general",
    ) -> EmbeddingBatchResult:
        """Generate embedding vectors for one or more texts."""
        if not texts:
            raise BadRequestError("向量化输入文本不能为空", code="EMPTY_EMBEDDING_INPUT")
        cleaned_texts = [t.strip() for t in texts]
        if any(not t for t in cleaned_texts):
            raise BadRequestError("向量化输入中包含空文本", code="EMPTY_EMBEDDING_INPUT")
        return await self.embed_items(
            [MultimodalEmbeddingItem(text=t) for t in cleaned_texts],
            is_query=is_query,
            task=task,
        )

    async def embed_text(
        self,
        text: str,
        *,
        is_query: bool = False,
        task: EmbeddingTask = "general",
    ) -> tuple[list[float], EmbeddingBatchResult]:
        """Generate a single embedding vector and return (vector, batch_meta)."""
        result = await self.embed_texts([text], is_query=is_query, task=task)
        return result.vectors[0], result

    async def embed_multimodal_item(
        self,
        item: MultimodalEmbeddingItem,
        *,
        is_query: bool = False,
        task: EmbeddingTask = "assets",
    ) -> tuple[list[float], EmbeddingBatchResult]:
        """Generate a single multimodal embedding vector and return (vector, batch_meta)."""
        result = await self.embed_items([item], is_query=is_query, task=task)
        return result.vectors[0], result

    async def caption_image(
        self,
        *,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        game_name: str = "",
        art_style_anchor: str = "",
        bound_entities: list[VlmEntityHint] | None = None,
    ) -> VlmCaptionResult:
        """Call OpenAI-compatible VLM /chat/completions to generate visual caption & tags."""
        cfg = await self.get_vlm_config()
        endpoint = build_model_endpoint(
            cfg.base_url,
            "/chat/completions",
            terminal_suffixes=("/chat/completions",),
        )
        data_uri = encode_image_data_uri(image_bytes, mime_type=mime_type)
        user_prompt = build_vlm_user_prompt(
            game_name=game_name,
            art_style_anchor=art_style_anchor,
            bound_entities=bound_entities,
        )

        body: dict[str, Any] = {
            "model": cfg.model,
            "messages": [
                {"role": "system", "content": VLM_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                },
            ],
            "max_tokens": 600,
            "temperature": 0.2,
        }

        response = await self._post_json(
            target="vlm",
            endpoint=endpoint,
            api_key=cfg.api_key,
            body=body,
            timeout=self._vlm_timeout,
        )

        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamModelError(
                "VLM 上游响应不是合法的 JSON 格式",
                code="INVALID_MODEL_RESPONSE",
                details={"endpoint": endpoint, "model": cfg.model},
            ) from exc

        raw_text = _extract_chat_message_text(payload)
        if not raw_text:
            raise UpstreamModelError(
                "VLM 返回成功，但未解析到有效的 choices[0].message.content 文本",
                code="INVALID_MODEL_RESPONSE",
                details={"endpoint": endpoint, "model": cfg.model},
            )

        return parse_vlm_output(raw_text, model=cfg.model)

    async def _post_json(
        self,
        *,
        target: str,
        endpoint: str,
        api_key: str,
        body: dict[str, Any],
        timeout: httpx.Timeout,
    ) -> httpx.Response:
        headers = _build_headers(api_key)
        if self._transport is not None:
            async with httpx.AsyncClient(
                timeout=timeout,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                return await self._post_json_with_client(
                    client=client,
                    target=target,
                    endpoint=endpoint,
                    headers=headers,
                    body=body,
                    timeout=timeout,
                )
        client = await self._get_shared_client()
        return await self._post_json_with_client(
            client=client,
            target=target,
            endpoint=endpoint,
            headers=headers,
            body=body,
            timeout=timeout,
        )

    async def _post_json_with_client(
        self,
        *,
        client: httpx.AsyncClient,
        target: str,
        endpoint: str,
        headers: dict[str, str],
        body: dict[str, Any],
        timeout: httpx.Timeout | None = None,
    ) -> httpx.Response:
        try:
            post_kwargs: dict[str, Any] = {"headers": headers, "json": body}
            if timeout is not None:
                post_kwargs["timeout"] = timeout
            response = await client.post(endpoint, **post_kwargs)
        except httpx.TimeoutException as exc:
            logger.warning("Model request timeout: target=%s endpoint=%s", target, endpoint)
            raise UpstreamModelError(
                f"请求 {target.upper()} 上游模型服务超时，请检查网络连通性、服务冷启动或模型负载",
                code="UPSTREAM_TIMEOUT",
                details={"target": target, "endpoint": endpoint},
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "Model request connection error: target=%s endpoint=%s err=%s",
                target,
                endpoint,
                exc,
            )
            raise UpstreamModelError(
                f"无法连接到 {target.upper()} 上游模型服务：{exc}",
                code="UPSTREAM_CONNECTION_ERROR",
                details={"target": target, "endpoint": endpoint},
            ) from exc

        if response.status_code >= 400:
            detail = _extract_upstream_error_detail(response)
            raise UpstreamModelError(
                f"{target.upper()} 上游返回 HTTP {response.status_code}：{detail}",
                code=_classify_http_error(response.status_code),
                details={
                    "target": target,
                    "endpoint": endpoint,
                    "upstreamStatus": response.status_code,
                },
            )

        return response

    @staticmethod
    def _extract_embedding_vectors(
        payload: Any,
        *,
        expected_count: int,
    ) -> list[list[float]]:
        if not isinstance(payload, dict):
            raise UpstreamModelError(
                "Embedding 响应格式非法，期望 JSON 对象",
                code="INVALID_MODEL_RESPONSE",
            )
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != expected_count:
            raise UpstreamModelError(
                f"Embedding 返回条数不匹配（期望 {expected_count} 条，实际 "
                f"{len(data) if isinstance(data, list) else 0} 条）",
                code="INVALID_MODEL_RESPONSE",
            )

        indexed_items: list[tuple[int, dict[str, Any]]] = []
        for pos, item in enumerate(data):
            if not isinstance(item, dict):
                raise UpstreamModelError(
                    "Embedding 响应 data 项格式非法",
                    code="INVALID_MODEL_RESPONSE",
                )
            idx = item.get("index", pos)
            if not isinstance(idx, int) or isinstance(idx, bool):
                idx = pos
            indexed_items.append((idx, item))

        indexed_items.sort(key=lambda pair: pair[0])

        vectors: list[list[float]] = []
        expected_dim: int | None = None
        for _, item in indexed_items:
            raw_vec = item.get("embedding")
            if not isinstance(raw_vec, list) or not raw_vec:
                raise UpstreamModelError(
                    "Embedding 响应缺少有效的浮点向量数组",
                    code="INVALID_MODEL_RESPONSE",
                )
            parsed_vec: list[float] = []
            for value in raw_vec:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise UpstreamModelError(
                        "Embedding 向量包含非数值元素",
                        code="INVALID_MODEL_RESPONSE",
                    )
                fval = float(value)
                if not math.isfinite(fval):
                    raise UpstreamModelError(
                        "Embedding 向量包含 NaN/Inf 非法数值",
                        code="INVALID_MODEL_RESPONSE",
                    )
                parsed_vec.append(fval)

            if expected_dim is None:
                expected_dim = len(parsed_vec)
            elif len(parsed_vec) != expected_dim:
                raise UpstreamModelError(
                    f"同批次返回的 Embedding 向量维度不一致（{expected_dim} vs {len(parsed_vec)}）",
                    code="INVALID_MODEL_RESPONSE",
                )
            vectors.append(parsed_vec)

        return vectors

    @staticmethod
    def _extract_rerank_results(
        payload: Any,
        *,
        document_count: int,
    ) -> list[RerankResultItem]:
        if not isinstance(payload, dict):
            raise UpstreamModelError(
                "Rerank 响应格式非法，期望 JSON 对象",
                code="INVALID_MODEL_RESPONSE",
            )
        candidates: Any = payload.get("results")
        if candidates is None and isinstance(payload.get("output"), dict):
            candidates = payload["output"].get("results")
        if candidates is None:
            candidates = payload.get("data")
        if not isinstance(candidates, list) or not candidates:
            raise UpstreamModelError(
                "Rerank 响应缺少有效的排序结果列表",
                code="INVALID_MODEL_RESPONSE",
            )

        parsed: list[RerankResultItem] = []
        seen_indices: set[int] = set()
        for item in candidates:
            if not isinstance(item, dict):
                raise UpstreamModelError(
                    "Rerank 响应条目格式非法",
                    code="INVALID_MODEL_RESPONSE",
                )
            raw_idx = item.get("index")
            if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
                raise UpstreamModelError(
                    "Rerank 响应条目缺少合法的整数 index",
                    code="INVALID_MODEL_RESPONSE",
                )
            if raw_idx < 0 or raw_idx >= document_count:
                raise UpstreamModelError(
                    f"Rerank 响应返回越界索引 {raw_idx}（候选总数 {document_count}）",
                    code="INVALID_MODEL_RESPONSE",
                )
            raw_score = item.get("relevance_score")
            if raw_score is None:
                raw_score = item.get("score")
            if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
                raise UpstreamModelError(
                    "Rerank 响应条目缺少有效的相关性分值",
                    code="INVALID_MODEL_RESPONSE",
                )
            score = float(raw_score)
            if not math.isfinite(score):
                raise UpstreamModelError(
                    "Rerank 响应包含 NaN/Inf 非法分值",
                    code="INVALID_MODEL_RESPONSE",
                )
            if raw_idx in seen_indices:
                continue
            seen_indices.add(raw_idx)
            parsed.append(RerankResultItem(index=raw_idx, score=score))

        if not parsed:
            raise UpstreamModelError(
                "Rerank 响应未包含有效的排序条目",
                code="INVALID_MODEL_RESPONSE",
            )
        parsed.sort(key=lambda entry: entry.score, reverse=True)
        return parsed
