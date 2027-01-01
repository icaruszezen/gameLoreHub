"""Pure ASGI middleware for request ID correlation, security headers, and optional token auth."""

from __future__ import annotations

import hmac
import json
import logging
import re
import time
import uuid
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.logging import request_id_var

logger = logging.getLogger("gamelorehub.http")

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"referrer-policy", b"no-referrer"),
)


def _extract_request_id(scope: Scope) -> str:
    for raw_name, raw_value in scope.get("headers", []):
        if raw_name.lower() == b"x-request-id":
            candidate = raw_value.decode("latin-1").strip()
            if _SAFE_REQUEST_ID_RE.match(candidate):
                return candidate
            break
    return uuid.uuid4().hex[:16]


def _extract_provided_token(scope: Scope) -> str:
    for raw_name, raw_value in scope.get("headers", []):
        name = raw_name.lower()
        if name == b"authorization":
            val = raw_value.decode("latin-1").strip()
            if val.lower().startswith("bearer "):
                return val[7:].strip()
        elif name == b"x-api-key":
            return raw_value.decode("latin-1").strip()
    return ""


def _requires_access_token(path: str, method: str) -> bool:
    if method.upper() == "OPTIONS":
        return False
    if path == "/api/v1/health":
        return False
    return path.startswith("/api/v1/") or path == "/mcp" or path.startswith("/mcp/")


class RequestContextMiddleware:
    """Attach X-Request-ID, baseline security headers, and optional access-token auth."""

    def __init__(self, app: ASGIApp, *, access_token: str = "") -> None:
        self.app = app
        self._access_token = access_token.strip()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _extract_request_id(scope)
        token = request_id_var.set(request_id)
        started_at = time.perf_counter()
        status_code: int | None = None
        method: str = scope.get("method", "?")
        path: str = scope.get("path", "")

        async def send_with_headers(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                existing_names = {name.lower() for name, _ in headers}
                if b"x-request-id" not in existing_names:
                    headers.append((b"x-request-id", request_id.encode("latin-1")))
                for sec_name, sec_value in _SECURITY_HEADERS:
                    if sec_name not in existing_names:
                        headers.append((sec_name, sec_value))
                message = {**message, "headers": headers}
            await send(message)

        try:
            if self._access_token and _requires_access_token(path, method):
                provided = _extract_provided_token(scope)
                if not provided or not hmac.compare_digest(provided, self._access_token):
                    payload = json.dumps(
                        {
                            "error": {
                                "code": "UNAUTHORIZED",
                                "message": (
                                    "访问受保护接口需要提供有效的访问令牌"
                                    "（Authorization: Bearer <token>）"
                                ),
                                "details": None,
                            },
                            "requestId": request_id,
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                    await send_with_headers(
                        {
                            "type": "http.response.start",
                            "status": 401,
                            "headers": [
                                (b"content-type", b"application/json; charset=utf-8"),
                                (b"content-length", str(len(payload)).encode("ascii")),
                                (b"www-authenticate", b"Bearer"),
                            ],
                        }
                    )
                    await send_with_headers(
                        {
                            "type": "http.response.body",
                            "body": payload,
                            "more_body": False,
                        }
                    )
                    return

            await self.app(scope, receive, send_with_headers)
        finally:
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            query_bytes: bytes = scope.get("query_string", b"")
            full_path = f"{path}?{query_bytes.decode('latin-1')}" if query_bytes else path
            code_display: Any = status_code if status_code is not None else "ERR"
            logger.info("%s %s -> %s (%.1fms)", method, full_path, code_display, elapsed_ms)
            request_id_var.reset(token)
