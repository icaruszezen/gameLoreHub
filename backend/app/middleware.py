"""Pure ASGI middleware for request ID correlation and access timing logs."""

from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.logging import request_id_var

logger = logging.getLogger("gamelorehub.http")

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _extract_request_id(scope: Scope) -> str:
    for raw_name, raw_value in scope.get("headers", []):
        if raw_name.lower() == b"x-request-id":
            candidate = raw_value.decode("latin-1").strip()
            if _SAFE_REQUEST_ID_RE.match(candidate):
                return candidate
            break
    return uuid.uuid4().hex[:16]


class RequestContextMiddleware:
    """Attach X-Request-ID to context and response headers without buffering streams."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _extract_request_id(scope)
        token = request_id_var.set(request_id)
        started_at = time.perf_counter()
        status_code: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                if not any(name.lower() == b"x-request-id" for name, _ in headers):
                    headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            method: str = scope.get("method", "?")
            path: str = scope.get("path", "")
            query_bytes: bytes = scope.get("query_string", b"")
            full_path = f"{path}?{query_bytes.decode('latin-1')}" if query_bytes else path
            code_display: Any = status_code if status_code is not None else "ERR"
            logger.info("%s %s -> %s (%.1fms)", method, full_path, code_display, elapsed_ms)
            request_id_var.reset(token)
