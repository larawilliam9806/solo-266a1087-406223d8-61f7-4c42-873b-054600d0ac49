"""FastAPI application factory.

Both API versions are mounted at the same time and remain fully readable
and writable while the seconds -> milliseconds backfill is in progress.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import Settings, settings as default_settings
from .database import init_db
from .routers import devices_v1, devices_v2, migration


def create_app(app_settings: Settings | None = None) -> FastAPI:
    app_settings = app_settings or default_settings

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Idempotent: creates a fresh DB or adds the ms column to a legacy one.
        init_db(app.state.settings.db_path)
        yield

    app = FastAPI(
        title="Device Heartbeat Online Migration API",
        version="1.0.0",
        description=(
            "v1 stores heartbeat periods in whole seconds (legacy "
            "configurator); v2 stores milliseconds. An online backfill "
            "migrates legacy rows in resumable batches without taking the "
            "service down."
        ),
        lifespan=lifespan,
    )
    app.state.settings = app_settings

    app.include_router(devices_v1.router)
    app.include_router(devices_v2.router)
    app.include_router(migration.router)

    @app.get("/health", tags=["meta"])
    def health() -> dict:
        return {"status": "ok"}

    return app


app = create_app()
