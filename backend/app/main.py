"""FastAPI application factory and ASGI entrypoint."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.config import Settings, get_settings
from app.errors import register_exception_handlers
from app.logging import configure_logging
from app.middleware import RequestContextMiddleware
from app.routers import health
from app.static_spa import register_spa_routes

logger = logging.getLogger("gamelorehub.app")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        frontend_ready = (active_settings.frontend_dist_dir / "index.html").is_file()
        logger.info(
            "Starting %s v%s (env=%s, data_dir=%s, frontend_dist_ready=%s)",
            active_settings.app_name,
            __version__,
            active_settings.env,
            active_settings.data_dir,
            frontend_ready,
        )
        yield
        logger.info("Shutting down %s", active_settings.app_name)

    application = FastAPI(
        title=active_settings.app_name,
        version=__version__,
        lifespan=lifespan,
    )
    application.state.settings = active_settings

    if active_settings.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=active_settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Request-ID"],
        )

    application.add_middleware(RequestContextMiddleware)
    register_exception_handlers(application)

    application.include_router(health.router)
    register_spa_routes(application, active_settings.frontend_dist_dir)

    return application


app = create_app()
