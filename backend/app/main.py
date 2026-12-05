"""FastAPI application factory.

Run from the ``backend`` folder with ``uvicorn app.main:create_app --factory``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import corrections, crossverify, documents, health, jobs, search
from app.config import Settings, get_settings
from app.deps import require_api_key
from app.errors import register_error_handlers
from app.queue import build_queue
from app.search import build_search_service
from app.storage.database import init_db, make_engine, make_session_factory
from app.storage.files import LocalFileStorage

API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app with its engine, session factory, queue and file storage on ``app.state``."""
    settings = settings or get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        init_db(engine)
        yield
        engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.queue = build_queue(settings, session_factory)
    app.state.file_storage = LocalFileStorage(settings.upload_dir)
    app.state.search = build_search_service(settings, engine)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_error_handlers(app)

    public = APIRouter(prefix=API_PREFIX)
    public.include_router(health.router)
    protected = APIRouter(prefix=API_PREFIX, dependencies=[Depends(require_api_key)])
    for module in (documents, jobs, corrections, search, crossverify):
        protected.include_router(module.router)
    app.include_router(public)
    app.include_router(protected)
    return app

