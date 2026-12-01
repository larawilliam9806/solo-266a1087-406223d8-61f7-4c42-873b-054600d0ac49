"""Legacy configurator API (v1): heartbeat period in whole seconds."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, status

from .. import database as db
from ..schemas import DeviceV1, DeviceV1Create, DeviceV1Save

router = APIRouter(prefix="/api/v1/devices", tags=["v1-legacy-seconds"])


def _serialize(row: sqlite3.Row) -> DeviceV1:
    # The old UI always sees rounded-up seconds, regardless of how the
    # canonical ms value was stored.
    if row["heartbeat_period_ms"] is not None:
        seconds = db.ms_to_seconds_ceil(row["heartbeat_period_ms"])
    else:
        seconds = row["heartbeat_period"]
    return DeviceV1(
        id=row["id"],
        name=row["name"],
        heartbeat_period=seconds,
        enabled=bool(row["enabled"]),
        revision=row["revision"],
    )


@router.get("", response_model=list[DeviceV1])
def list_devices(request: Request) -> list[DeviceV1]:
    with db.get_conn(request.app.state.settings) as conn:
        return [_serialize(row) for row in db.list_devices(conn)]


@router.get("/{device_id}", response_model=DeviceV1)
def get_device(device_id: int, request: Request) -> DeviceV1:
    with db.get_conn(request.app.state.settings) as conn:
        row = db.get_device(conn, device_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found")
        return _serialize(row)


@router.post("", response_model=DeviceV1, status_code=status.HTTP_201_CREATED)
def create_device(payload: DeviceV1Create, request: Request) -> DeviceV1:
    with db.get_conn(request.app.state.settings) as conn:
        try:
            row = db.create_device(
                conn,
                name=payload.name,
                heartbeat_period=payload.heartbeat_period,
                enabled=payload.enabled,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"device name already exists: {exc}"
            ) from exc
        return _serialize(row)


@router.put("/{device_id}", response_model=DeviceV1)
def save_device(
    device_id: int, payload: DeviceV1Save, request: Request
) -> DeviceV1:
    with db.get_conn(request.app.state.settings) as conn:
        row, conflict = db.update_legacy(
            conn,
            device_id=device_id,
            expected_revision=payload.revision,
            seconds=payload.heartbeat_period,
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
