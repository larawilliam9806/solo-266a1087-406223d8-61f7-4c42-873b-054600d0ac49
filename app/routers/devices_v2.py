"""New configurator API (v2): heartbeat period in milliseconds."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, HTTPException, Request, status

from .. import database as db
from ..schemas import DeviceV2, DeviceV2Create, DeviceV2Save

router = APIRouter(prefix="/api/v2/devices", tags=["v2-milliseconds"])


def _serialize(row: sqlite3.Row) -> DeviceV2:
    if row["heartbeat_period_ms"] is not None:
        ms = row["heartbeat_period_ms"]
    else:
        # Not backfilled yet: derive ms on read so the new UI still works.
        ms = db.seconds_to_ms(row["heartbeat_period"])
    return DeviceV2(
        id=row["id"],
        name=row["name"],
        heartbeat_period_ms=ms,
        enabled=bool(row["enabled"]),
        revision=row["revision"],
    )


@router.get("", response_model=list[DeviceV2])
def list_devices(request: Request) -> list[DeviceV2]:
    with db.get_conn(request.app.state.settings) as conn:
        return [_serialize(row) for row in db.list_devices(conn)]


@router.get("/{device_id}", response_model=DeviceV2)
def get_device(device_id: int, request: Request) -> DeviceV2:
    with db.get_conn(request.app.state.settings) as conn:
        row = db.get_device(conn, device_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        return _serialize(row)


@router.post("", response_model=DeviceV2, status_code=status.HTTP_201_CREATED)
def create_device(payload: DeviceV2Create, request: Request) -> DeviceV2:
    with db.get_conn(request.app.state.settings) as conn:
        try:
            row = db.create_device(
                conn,
                name=payload.name,
                heartbeat_period_ms=payload.heartbeat_period_ms,
                enabled=payload.enabled,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"device name already exists: {exc}"
            ) from exc
        return _serialize(row)


@router.put("/{device_id}", response_model=DeviceV2)
def save_device(
    device_id: int, payload: DeviceV2Save, request: Request
) -> DeviceV2:
    with db.get_conn(request.app.state.settings) as conn:
        row, conflict = db.update_v2(
            conn,
            device_id=device_id,
            expected_revision=payload.revision,
            period_ms=payload.heartbeat_period_ms,
            enabled=payload.enabled,
        )
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        if conflict:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"revision {payload.revision} is stale; "
                f"current revision is {row['revision']}",
            )
        return _serialize(row)
