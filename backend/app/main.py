"""FastAPI application factory and ASGI entrypoint."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.config import Settings, get_settings
from app.db.game_context import GameContextManager
from app.db.global_db import GlobalDatabase
from app.errors import register_exception_handlers
from app.logging import configure_logging
from app.middleware import RequestContextMiddleware
from app.routers import assets, entities, games, health
from app.routers import settings as settings_router
from app.services.asset_service import AssetService
from app.services.entity_service import EntityService
from app.services.game_service import GameService
from app.services.model_probe import ModelProbeService
from app.services.settings_service import SettingsService
from app.static_spa import register_spa_routes

logger = logging.getLogger("gamelorehub.app")


def create_app(
    settings: Settings | None = None,
    *,
    probe_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)

    global_db = GlobalDatabase(active_settings.data_dir)
    context_manager = GameContextManager(active_settings.data_dir)
    settings_service = SettingsService(global_db)
    model_probe_service = ModelProbeService(
        settings_service,
        transport=probe_transport,
    )
    game_service = GameService(
        global_db=global_db,
        context_manager=context_manager,
        settings_service=settings_service,
    )
    entity_service = EntityService(
        global_db=global_db,
        context_manager=context_manager,
    )
    asset_service = AssetService(
        global_db=global_db,
        context_manager=context_manager,
        max_asset_size_bytes=active_settings.max_asset_size_bytes,
        thumb_max_edge=active_settings.asset_thumb_max_edge,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await global_db.initialize()
        context_manager.ensure_root_dir()
        frontend_ready = (active_settings.frontend_dist_dir / "index.html").is_file()
        logger.info(
            "Starting %s v%s (env=%s, data_dir=%s, frontend_dist_ready=%s)",
            active_settings.app_name,
            __version__,
            active_settings.env,
            active_settings.data_dir,
            frontend_ready,
        )
        try:
            yield
        finally:
            await context_manager.close_all()
            await global_db.close()
            logger.info("Shutting down %s", active_settings.app_name)

    application = FastAPI(
        title=active_settings.app_name,
        version=__version__,
        lifespan=lifespan,
    )
    application.state.settings = active_settings
    application.state.global_db = global_db
    application.state.game_context_manager = context_manager
    application.state.settings_service = settings_service
    application.state.model_probe_service = model_probe_service
    application.state.game_service = game_service
    application.state.entity_service = entity_service
    application.state.asset_service = asset_service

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
    application.include_router(settings_router.router)
    application.include_router(games.router)
    application.include_router(entities.router)
    application.include_router(assets.router)
    register_spa_routes(application, active_settings.frontend_dist_dir)

    return application


app = create_app()
