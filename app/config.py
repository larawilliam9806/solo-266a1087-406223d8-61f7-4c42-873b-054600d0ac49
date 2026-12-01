"""Runtime configuration.

Everything can be overridden with environment variables so that the same
image works both under Docker Compose and in the local self-tests.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    db_path: str = os.environ.get("DB_PATH", "/data/devices.db")
    # Default cap used by POST /admin/migration/run when no body is sent.
    default_batch_limit: int = _env_int("DEFAULT_BATCH_LIMIT", 100)
    # Hard ceiling for a single migration batch.
    max_batch_limit: int = _env_int("MAX_BATCH_LIMIT", 10_000)


settings = Settings()
