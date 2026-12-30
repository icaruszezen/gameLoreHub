"""Production static hosting and SPA history fallback for frontend/dist."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from starlette.routing import Match, Route
from starlette.types import Scope

from app.errors import NotFoundError, ServiceUnavailableError

_RESERVED_PREFIXES = ("api", "mcp")


def _is_reserved_path(path: str) -> bool:
    first_segment = path.strip("/").split("/", 1)[0]
    return first_segment in _RESERVED_PREFIXES


def _safe_resolve_under(root: Path, relative_path: str) -> Path | None:
    if not relative_path or relative_path.startswith("/") or "\\" in relative_path:
        return None
    root_resolved = root.resolve()
    candidate = (root_resolved / relative_path).resolve()
    if not candidate.is_relative_to(root_resolved):
        return None
    return candidate


class _SpaRoute(Route):
    """Catch-all static & SPA route that never matches /api or /mcp paths."""

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http" and _is_reserved_path(scope.get("path", "")):
            return Match.NONE, {}
        return super().matches(scope)


def register_spa_routes(app: FastAPI, dist_dir: Path) -> None:
    """Mount static asset serving and SPA fallback without shadowing /api or /mcp."""

    async def serve_spa(request: Request) -> FileResponse:
        full_path: str = request.path_params.get("full_path", "")

        index_file = dist_dir / "index.html"
        if not index_file.is_file():
            raise ServiceUnavailableError(
                code="FRONTEND_NOT_BUILT",
                message=(
                    "未找到前端构建产物（frontend/dist/index.html）。"
                    "开发环境请访问 Vite 服务，生产单进程模式请先执行前端构建。"
                ),
                details={"hint": "make dev 或 make build && make start"},
            )

        cleaned = full_path.strip("/")
        if cleaned:
            candidate = _safe_resolve_under(dist_dir, cleaned)
            if candidate is None:
                raise NotFoundError(code="NOT_FOUND", message="请求的静态资源路径非法")
            if candidate.is_file():
                headers = (
                    {"Cache-Control": "public, max-age=31536000, immutable"}
                    if cleaned.startswith("assets/")
                    else None
                )
                return FileResponse(candidate, headers=headers)
            if cleaned.startswith("assets/"):
                raise NotFoundError(
                    code="ASSET_NOT_FOUND",
                    message=f"未找到前端静态资源: /{cleaned}",
                )

        return FileResponse(
            index_file,
            headers={"Cache-Control": "no-cache"},
        )

    app.router.routes.append(
        _SpaRoute(
            "/{full_path:path}",
            endpoint=serve_spa,
            methods=["GET", "HEAD"],
            include_in_schema=False,
        )
    )
