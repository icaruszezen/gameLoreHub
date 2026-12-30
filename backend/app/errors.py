"""Unified application exceptions and FastAPI error response handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.logging import request_id_var

logger = logging.getLogger("gamelorehub.errors")

_HTTP_STATUS_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    422: "VALIDATION_ERROR",
    429: "TOO_MANY_REQUESTS",
    500: "INTERNAL_SERVER_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}


class AppError(Exception):
    """Base structured exception for predictable API error responses."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int = 400,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


class BadRequestError(AppError):
    """400 Bad Request."""

    def __init__(self, message: str, *, code: str = "BAD_REQUEST", details: Any = None) -> None:
        super().__init__(code=code, message=message, status_code=400, details=details)


class NotFoundError(AppError):
    """404 Not Found."""

    def __init__(self, message: str, *, code: str = "NOT_FOUND", details: Any = None) -> None:
        super().__init__(code=code, message=message, status_code=404, details=details)


class ConflictError(AppError):
    """409 Conflict."""

    def __init__(self, message: str, *, code: str = "CONFLICT", details: Any = None) -> None:
        super().__init__(code=code, message=message, status_code=409, details=details)


class ServiceUnavailableError(AppError):
    """503 Service Unavailable."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SERVICE_UNAVAILABLE",
        details: Any = None,
    ) -> None:
        super().__init__(code=code, message=message, status_code=503, details=details)


def build_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a JSONResponse adhering to the unified API error envelope."""
    request_id = request_id_var.get()
    payload = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
        },
        "requestId": request_id,
    }
    return JSONResponse(status_code=status_code, content=payload, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    """Register unified handlers for domain, HTTP, validation, and unexpected errors."""

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("AppError [%s]: %s", exc.code, exc.message)
        else:
            logger.warning("AppError [%s] (%d): %s", exc.code, exc.status_code, exc.message)
        return build_error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        code = _HTTP_STATUS_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
        message = exc.detail if isinstance(exc.detail, str) else "请求处理失败"
        details = None if isinstance(exc.detail, str) else exc.detail
        logger.warning("HTTPException [%s] (%d): %s", code, exc.status_code, message)
        return build_error_response(
            status_code=exc.status_code,
            code=code,
            message=message,
            details=details,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": err.get("msg", ""),
                "type": err.get("type", ""),
            }
            for err in exc.errors()
        ]
        logger.warning("Validation error: %s", errors)
        return build_error_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message="请求参数校验失败",
            details=errors,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception: %s", exc)
        return build_error_response(
            status_code=500,
            code="INTERNAL_SERVER_ERROR",
            message="服务器内部错误，请查看后端日志获取详情",
            details=None,
        )
