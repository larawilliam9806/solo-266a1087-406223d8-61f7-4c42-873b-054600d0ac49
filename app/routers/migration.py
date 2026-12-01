"""Ops endpoints: drive the seconds -> milliseconds online backfill."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from .. import database as db
from ..schemas import MigrationRunRequest, MigrationRunResult, MigrationStatus

router = APIRouter(prefix="/admin/migration", tags=["migration"])


@router.get("/status", response_model=MigrationStatus)
def status(request: Request) -> MigrationStatus:
    with db.get_conn(request.app.state.settings) as conn:
        return MigrationStatus(**db.migration_progress(conn))


@router.get("/remaining")
def remaining(request: Request) -> dict:
    """Convenience endpoint ops can poll: rows still in legacy seconds."""
    with db.get_conn(request.app.state.settings) as conn:
        progress = db.migration_progress(conn)
        return {"remaining_rows": progress["remaining_rows"], "done": progress["done"]}


@router.post("/run", response_model=MigrationRunResult)
def run(payload: MigrationRunRequest, request: Request) -> MigrationRunResult:
    """Convert at most ``batch_limit`` rows.

    The high-water mark is committed inside the same transaction, so a
    restart simply continues at the next untouched row.
    """
    settings = request.app.state.settings
    batch_limit = (
        payload.batch_limit
        if payload.batch_limit is not None
        else settings.default_batch_limit
    )
    if batch_limit > settings.max_batch_limit:
        raise HTTPException(
            422,
            f"batch_limit {batch_limit} exceeds maximum "
            f"{settings.max_batch_limit}",
        )
    with db.get_conn(settings) as conn:
        return MigrationRunResult(**db.run_backfill_batch(conn, batch_limit=batch_limit))
