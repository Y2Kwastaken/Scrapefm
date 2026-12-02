"""FastAPI application factory.

    uvicorn lastfm_scraper.api.app:create_app --factory
    lastfm-scrape serve
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from lastfm_scraper import __version__
from lastfm_scraper.api.routes import collection, exports, listening, users
from lastfm_scraper.api.schemas import COMMON
from lastfm_scraper.api.security import HostHeaderMiddleware, require_read
from lastfm_scraper.collector import BrowserFetcher, CollectionManager, Fetcher
from lastfm_scraper.config import Settings, get_settings
from lastfm_scraper.db import make_engine, make_session_factory

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, session_factory: sessionmaker[Session] | None = None,
               fetcher_factory: Callable[[], Fetcher] | None = None, enable_collection: bool = True,
               migrate: bool = True) -> FastAPI:
    """Build the app. Tests inject a session factory and a fake fetcher; by default the
    database from settings is migrated to the latest schema and the browser is used."""
    settings = settings or get_settings()
    engine = None
    if session_factory is None:
        if settings.database_url.startswith("sqlite:///"):
            from pathlib import Path

            Path(settings.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        engine = make_engine(settings.database_url)
        if migrate:
            from lastfm_scraper.db.migrate import upgrade

            upgrade(engine)
        session_factory = make_session_factory(engine)

    manager = None
    if enable_collection:
        manager = CollectionManager(session_factory, fetcher_factory or (lambda: BrowserFetcher(settings)), settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if manager is not None and manager.is_running:
            log.info("Shutting down: stopping the active collection run")
            manager.stop(wait=60)
        if engine is not None:
            engine.dispose()

    app = FastAPI(
        title="Last.fm profile scraper",
        version=__version__,
        description="Collected Last.fm listening data (scrobbles, loved tracks, charts, reports, tags) "
                    "and control of the browser-based collector.",
        lifespan=lifespan,
    )
    if settings.api_token is not None and not settings.api_token.get_secret_value().strip():
        raise ValueError("LASTFM_API_TOKEN is set but empty")
    app.add_middleware(HostHeaderMiddleware, allowed_hosts=settings.api_allowed_hosts)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.manager = manager

    @app.get("/api/health", tags=["meta"], summary="Liveness and database check (no authentication)")
    def health():
        with session_factory() as s:
            s.execute(text("SELECT 1"))
        return {"status": "ok", "version": __version__, "collection_enabled": manager is not None}

    for module in (users, listening, exports, collection):
        app.include_router(module.router, prefix="/api", dependencies=[Depends(require_read)], responses=COMMON)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        # Log the traceback; never leak internals (paths, SQL) to clients.
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "internal server error"}, status_code=500)
    return app
