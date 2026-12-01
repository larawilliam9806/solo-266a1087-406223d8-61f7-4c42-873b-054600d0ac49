"""Pydantic request/response models for both API versions."""
from __future__ import annotations

from pydantic import BaseModel, Field


# --- shared --------------------------------------------------------------

class ErrorBody(BaseModel):
    detail: str


# --- v1: legacy configurator, whole seconds ------------------------------

class DeviceV1Create(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    heartbeat_period: int = Field(gt=0, le=24 * 3600,
                                  description="heartbeat period in whole seconds")
    enabled: bool = True


class DeviceV1Save(BaseModel):
    # The revision the configurator last saw; a stale value rejects the
    # entire write (HTTP 409).
    revision: int = Field(ge=1)
    heartbeat_period: int = Field(gt=0, le=24 * 3600)
    enabled: bool = True


class DeviceV1(BaseModel):
    id: int
    name: str
    # Rounded-up seconds view of the canonical ms period.
    heartbeat_period: int
    enabled: bool
    revision: int


# --- v2: new configurator, milliseconds ----------------------------------

class DeviceV2Create(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    heartbeat_period_ms: int = Field(gt=0, le=24 * 3600 * 1000,
                                     description="heartbeat period in milliseconds")
    enabled: bool = True


class DeviceV2Save(BaseModel):
    revision: int = Field(ge=1)
    heartbeat_period_ms: int = Field(gt=0, le=24 * 3600 * 1000)
    enabled: bool = True


class DeviceV2(BaseModel):
    id: int
    name: str
    heartbeat_period_ms: int
    enabled: bool
    revision: int


# --- admin / migration ---------------------------------------------------

class MigrationRunRequest(BaseModel):
    batch_limit: int | None = Field(default=None, gt=0)


class MigrationStatus(BaseModel):
    last_migrated_id: int
    total_rows: int
    migrated_rows: int
    remaining_rows: int
    done: bool


class MigrationRunResult(MigrationStatus):
    batch_converted: int
    converted: list[dict]
