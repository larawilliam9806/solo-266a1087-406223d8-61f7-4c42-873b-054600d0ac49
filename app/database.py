"""SQLite access layer.

Schema evolution
----------------
The legacy configurator stores the heartbeat period as whole seconds in
``devices.heartbeat_period``.  The online migration adds a nullable
``heartbeat_period_ms`` column which becomes the canonical value (ms).

Rows written by the *new* configurator always have a ms value; rows still
written by the *old* configurator have a NULL ms value and are picked up by
the background backfill.  A dedicated ``migration_state`` row keeps the
high-water mark (last migrated rowid) so the backfill resumes after a
restart and reports the number of rows still waiting.
"""
from __future__ import annotations

import math
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .config import Settings


def _connect(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    # Don't open implicit DML transactions for us: every write block uses
    # an explicit BEGIN/COMMIT below.
    conn.isolation_level = None
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# --- DDL -----------------------------------------------------------------

# Legacy table as shipped in the old (seconds-only) sample database.
LEGACY_SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL UNIQUE,
    heartbeat_period INTEGER NOT NULL,
    enabled          INTEGER NOT NULL DEFAULT 1,
    revision         INTEGER NOT NULL DEFAULT 1
)
"""

MIGRATION_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS migration_state (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    last_migrated_id INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
)
"""


def init_db(db_path: str) -> None:
    """Create the schema on a fresh database and upgrade a legacy one.

    The upgrade only *adds* a nullable column; existing rows and their
    revisions are untouched.  The actual unit conversion happens lazily in
    the backfill so a crashed start never leaves half-converted data.
    """
    conn = _connect(db_path)
    try:
        conn.execute(LEGACY_SCHEMA)
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(devices)")}
        if "heartbeat_period_ms" not in cols:
            conn.execute(
                "ALTER TABLE devices ADD COLUMN heartbeat_period_ms INTEGER"
            )
        conn.execute(MIGRATION_STATE_SCHEMA)
        conn.execute(
            "INSERT OR IGNORE INTO migration_state (id, last_migrated_id) "
            "VALUES (1, 0)"
        )
    finally:
        conn.close()


# --- connection management ----------------------------------------------

@contextmanager
def get_conn(settings: Settings) -> Iterator[sqlite3.Connection]:
    conn = _connect(settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


# --- unit conversion helpers --------------------------------------------

def seconds_to_ms(seconds: int) -> int:
    return int(seconds) * 1000


def ms_to_seconds_ceil(ms: int) -> int:
    """What the old configurator sees: seconds rounded *up*."""
    return math.ceil(int(ms) / 1000)


# --- device queries ------------------------------------------------------

def get_device(conn: sqlite3.Connection, device_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM devices WHERE id = ?", (device_id,)
    ).fetchone()


def list_devices(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM devices ORDER BY id"))


def create_device(
    conn: sqlite3.Connection,
    *,
    name: str,
    enabled: bool,
    heartbeat_period: int | None = None,
    heartbeat_period_ms: int | None = None,
) -> sqlite3.Row:
    """Insert a row from either configurator version.

    Exactly one of the two period representations is supplied; the other
    side is derived so both APIs keep working while migration is in flight.
    """
    if heartbeat_period_ms is not None:
        ms = int(heartbeat_period_ms)
        seconds = ms_to_seconds_ceil(ms)
    else:
        assert heartbeat_period is not None
        seconds = int(heartbeat_period)
        ms = seconds_to_ms(seconds)

    cur = conn.execute(
        "INSERT INTO devices "
        "(name, heartbeat_period, heartbeat_period_ms, enabled, revision) "
        "VALUES (?, ?, ?, ?, 1)",
        (name, seconds, ms, 1 if enabled else 0),
    )
    return get_device(conn, cur.lastrowid)  # type: ignore[arg-type]


def update_legacy(
    conn: sqlite3.Connection,
    *,
    device_id: int,
    expected_revision: int,
    seconds: int,
    enabled: bool,
) -> tuple[sqlite3.Row | None, bool]:
    """Old-configurator write with optimistic locking.

    Returns ``(row, conflict)``.  ``conflict=True`` means the supplied
    revision was stale and the whole write was rejected.

    Rules (see README):
      * unchanged seconds -> only ``enabled`` is written, the real ms period
        is preserved, and the revision is NOT bumped;
      * changed seconds   -> the period is overwritten (sec -> ms) and the
        revision is bumped like any normal edit.
    """
    row = get_device(conn, device_id)
    if row is None:
        return None, False
    if row["revision"] != expected_revision:
        return row, True

    currently_seen_seconds = ms_to_seconds_ceil(
        row["heartbeat_period_ms"]
        if row["heartbeat_period_ms"] is not None
        else seconds_to_ms(row["heartbeat_period"])
    )

    conn.execute("BEGIN")
    try:
        if seconds == currently_seen_seconds:
            # Round-trip save: touch start/stop only, keep the real period.
            conn.execute(
                "UPDATE devices SET enabled = ? WHERE id = ? AND revision = ?",
                (1 if enabled else 0, device_id, expected_revision),
            )
        else:
            # User actually changed the (rounded) seconds value: overwrite
            # the real period and bump the revision.
            conn.execute(
                "UPDATE devices SET heartbeat_period = ?, "
                "heartbeat_period_ms = ?, enabled = ?, revision = revision + 1 "
                "WHERE id = ? AND revision = ?",
                (seconds, seconds_to_ms(seconds), 1 if enabled else 0,
                 device_id, expected_revision),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return get_device(conn, device_id), False


def update_v2(
    conn: sqlite3.Connection,
    *,
    device_id: int,
    expected_revision: int,
    period_ms: int,
    enabled: bool,
) -> tuple[sqlite3.Row | None, bool]:
    """New-configurator write with optimistic locking."""
    row = get_device(conn, device_id)
    if row is None:
        return None, False
    if row["revision"] != expected_revision:
        return row, True

    seconds = ms_to_seconds_ceil(period_ms)
    conn.execute("BEGIN")
    try:
        conn.execute(
            "UPDATE devices SET heartbeat_period_ms = ?, heartbeat_period = ?, "
            "enabled = ?, revision = revision + 1 "
            "WHERE id = ? AND revision = ?",
            (period_ms, seconds, 1 if enabled else 0,
             device_id, expected_revision),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return get_device(conn, device_id), False


# --- migration backfill --------------------------------------------------

def migration_progress(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return migration counts from one committed snapshot.

    All reads run inside a single read transaction, so ``total_rows``,
    ``migrated_rows`` and ``remaining_rows`` always describe the same
    committed state even while a configurator save commits in the middle of
    the query.  WAL readers never block writers, so the status endpoint does
    not interfere with ongoing saves.
    """
    conn.execute("BEGIN")
    try:
        state = conn.execute(
            "SELECT last_migrated_id FROM migration_state WHERE id = 1"
        ).fetchone()
        last_id = int(state["last_migrated_id"]) if state else 0
        total = int(
            conn.execute("SELECT COUNT(*) AS c FROM devices").fetchone()["c"]
        )
        remaining = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM devices "
                "WHERE heartbeat_period_ms IS NULL"
            ).fetchone()["c"]
        )
        migrated = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM devices "
                "WHERE heartbeat_period_ms IS NOT NULL"
            ).fetchone()["c"]
        )
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    return {
        "last_migrated_id": last_id,
        "total_rows": total,
        "migrated_rows": migrated,
        "remaining_rows": remaining,
        "done": remaining == 0,
    }


def run_backfill_batch(
    conn: sqlite3.Connection, *, batch_limit: int
) -> dict[str, Any]:
    """Convert up to ``batch_limit`` legacy rows in one transaction.

    Only rows with ``heartbeat_period_ms IS NULL`` are touched, so a period
    already saved by either configurator is never overwritten.  The revision
    column is deliberately excluded from the UPDATE: pure unit conversion
    must not look like a configuration edit.

    The transaction starts with ``BEGIN IMMEDIATE``, which takes the WAL write
    lock before any read.  A deferred transaction would hold a read snapshot
    during the SELECT and then fail with ``SQLITE_BUSY_SNAPSHOT`` (a plain
    save by either configurator commits in between, and the busy handler does
    not retry that error), surfacing as an HTTP 500.  With the write lock
    acquired up front, concurrent saves simply wait on ``busy_timeout`` and
    then proceed.

    On any failure the whole transaction is rolled back: neither the
    conversions nor the high-water mark take effect, and a restart resumes
    from the previously committed checkpoint.
    """
    # Acquire the write lock before entering the try block: if this itself
    # times out there is no transaction to roll back, so let it propagate.
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute(
            "SELECT id, heartbeat_period FROM devices "
            "WHERE heartbeat_period_ms IS NULL ORDER BY id LIMIT ?",
            (batch_limit,),
        ).fetchall()

        converted: list[dict[str, Any]] = []
        max_id: int | None = None
        for row in rows:
            ms = seconds_to_ms(row["heartbeat_period"])
            cur = conn.execute(
                "UPDATE devices SET heartbeat_period_ms = ? "
                "WHERE id = ? AND heartbeat_period_ms IS NULL",
                (ms, row["id"]),
            )
            # Only report rows this batch actually converted.  The write lock
            # makes the re-check redundant in practice, but rowcount keeps the
            # result honest if the condition ever stops matching.
            if cur.rowcount == 1:
                converted.append(
                    {"id": row["id"], "heartbeat_period_ms": ms}
                )
                max_id = row["id"]

        if max_id is not None:
            conn.execute(
                "UPDATE migration_state SET last_migrated_id = ?, "
                "updated_at = datetime('now') WHERE id = 1",
                (max_id,),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    progress = migration_progress(conn)
    progress["batch_converted"] = len(converted)
    progress["converted"] = converted
    return progress
