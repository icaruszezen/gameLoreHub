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
from app.mcp import MCP_ENDPOINT_PATH, create_mcp_server, mount_mcp_routes
from app.middleware import RequestContextMiddleware
from app.routers import assets, documents, entities, games, health, jobs, search
from app.routers import settings as settings_router
from app.services.asset_service import AssetService
from app.services.asset_vector_service import AssetVectorService
from app.services.document_service import DocumentService
from app.services.entity_service import EntityService
from app.services.game_service import GameService
from app.services.lore_vector_service import LoreVectorService
from app.services.model_client import ModelClientService
from app.services.model_probe import ModelProbeService
from app.services.search_service import SearchService
from app.services.settings_service import SettingsService
from app.static_spa import register_spa_routes
from app.workers.job_manager import JobManager

logger = logging.getLogger("gamelorehub.app")


def create_app(
    settings: Settings | None = None,
    *,
    probe_transport: httpx.AsyncBaseTransport | None = None,
    model_transport: httpx.AsyncBaseTransport | None = None,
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
    model_client_service = ModelClientService(
        settings_service,
        transport=model_transport if model_transport is not None else probe_transport,
    )
    asset_vector_service = AssetVectorService(
        global_db=global_db,
        context_manager=context_manager,
        settings_service=settings_service,
        model_client=model_client_service,
    )
    lore_vector_service = LoreVectorService(
        global_db=global_db,
        context_manager=context_manager,
        model_client=model_client_service,
    )
    search_service = SearchService(
        global_db=global_db,
        context_manager=context_manager,
        settings_service=settings_service,
        model_client=model_client_service,
        asset_vector_service=asset_vector_service,
    )
    job_manager = JobManager(
        global_db=global_db,
        context_manager=context_manager,
        model_client=model_client_service,
        vector_service=asset_vector_service,
        lore_vector_service=lore_vector_service,
    )
    game_service = GameService(
        global_db=global_db,
        context_manager=context_manager,
        settings_service=settings_service,
    )
    entity_service = EntityService(
        global_db=global_db,
        context_manager=context_manager,
        vector_service=asset_vector_service,
    )
    asset_service = AssetService(
        global_db=global_db,
        context_manager=context_manager,
        settings_service=settings_service,
        vector_service=asset_vector_service,
        job_manager=job_manager,
        max_asset_size_bytes=active_settings.max_asset_size_bytes,
        max_assets_per_upload_batch=active_settings.max_assets_per_upload_batch,
        thumb_max_edge=active_settings.asset_thumb_max_edge,
    )
    document_service = DocumentService(
        global_db=global_db,
        context_manager=context_manager,
        settings_service=settings_service,
        lore_vector_service=lore_vector_service,
        job_manager=job_manager,
        max_document_size_bytes=active_settings.max_document_size_bytes,
        max_upload_files_per_batch=active_settings.max_documents_per_upload_batch,
    )
    mcp_server = create_mcp_server(
        settings=active_settings,
        game_service=game_service,
        entity_service=entity_service,
        asset_service=asset_service,
        search_service=search_service,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await global_db.initialize()
        context_manager.ensure_root_dir()
        frontend_ready = (active_settings.frontend_dist_dir / "index.html").is_file()
        logger.info(
            "Starting %s v%s (env=%s, data_dir=%s, frontend_dist_ready=%s, mcp=%s)",
            active_settings.app_name,
            __version__,
            active_settings.env,
            active_settings.data_dir,
            frontend_ready,
            MCP_ENDPOINT_PATH,
        )
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            await job_manager.shutdown()
            await model_client_service.aclose()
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
    application.state.model_client_service = model_client_service
    application.state.asset_vector_service = asset_vector_service
    application.state.lore_vector_service = lore_vector_service
    application.state.search_service = search_service
    application.state.job_manager = job_manager
    application.state.game_service = game_service
    application.state.entity_service = entity_service
    application.state.asset_service = asset_service
    application.state.document_service = document_service
    application.state.mcp_server = mcp_server
    application.state.mcp_path = MCP_ENDPOINT_PATH

    if active_settings.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=active_settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Request-ID", "Mcp-Session-Id"],
        )

    application.add_middleware(
        RequestContextMiddleware,
        access_token=active_settings.access_token,
    )
    register_exception_handlers(application)

    application.include_router(health.router)
    application.include_router(settings_router.router)
    application.include_router(games.router)
    application.include_router(entities.router)
    application.include_router(documents.router)
    application.include_router(assets.router)
    application.include_router(jobs.router)
    application.include_router(search.router)
    mount_mcp_routes(application, mcp_server, settings=active_settings)
    register_spa_routes(application, active_settings.frontend_dist_dir)

    return application


app = create_app()
