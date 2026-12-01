"""Generate a legacy, seconds-only sample SQLite database.

The resulting database deliberately uses the *old* schema: there is no
``heartbeat_period_ms`` column and no ``migration_state`` table.  The API
startup performs the additive schema upgrade and the backfill endpoints do
the actual data conversion.

Usage:
    python scripts/create_sample_db.py sample/legacy_devices.db
"""
from __future__ import annotations

import os
import sqlite3
import sys

LEGACY_ROWS = [
    # name, heartbeat_period (seconds), enabled
    ("gateway-alpha", 30, 1),
    ("gateway-beta", 45, 1),
    ("sensor-hall-1", 60, 1),
    ("sensor-hall-2", 60, 0),
    ("sensor-warehouse", 120, 1),
    ("camera-door", 5, 1),
    ("camera-yard", 17, 0),
    ("hvac-rooftop", 300, 1),
    ("meter-water", 90, 1),
    ("controller-line-a", 1, 1),
]


def create_sample_db(path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.exists(path):
        os.remove(path)

    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            CREATE TABLE devices (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                name             TEXT NOT NULL UNIQUE,
                heartbeat_period INTEGER NOT NULL,
                enabled          INTEGER NOT NULL DEFAULT 1,
                revision         INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        conn.executemany(
            "INSERT INTO devices (name, heartbeat_period, enabled, revision) "
            "VALUES (?, ?, ?, 1)",
            LEGACY_ROWS,
        )
        conn.commit()
    finally:
        conn.close()
    print(f"wrote legacy sample database with {len(LEGACY_ROWS)} devices: {path}")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "sample/legacy_devices.db"
    create_sample_db(target)
