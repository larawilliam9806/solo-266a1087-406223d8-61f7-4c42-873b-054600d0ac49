"""Backfill mechanics: additive schema, batching, resume, no clobber."""
from __future__ import annotations

import sqlite3
import threading

import pytest

from app import database as db


def test_startup_adds_ms_column_and_state_table(raw_conn: sqlite3.Connection, client):
    cols = [r[1] for r in raw_conn.execute("PRAGMA table_info(devices)")]
    assert "heartbeat_period_ms" in cols
    tables = [
        r[0]
        for r in raw_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    ]
    assert "migration_state" in tables
    # Legacy data itself is untouched at startup (lazy backfill).
    null_ms = raw_conn.execute(
        "SELECT COUNT(*) FROM devices WHERE heartbeat_period_ms IS NULL"
    ).fetchone()[0]
    assert null_ms == 10
    state = raw_conn.execute(
        "SELECT last_migrated_id FROM migration_state WHERE id=1"
    ).fetchone()[0]
    assert state == 0


def test_backfill_batch_respects_limit_and_converts_units(client):
    r = client.post("/admin/migration/run", json={"batch_limit": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["batch_converted"] == 3
    assert body["remaining_rows"] == 7
    assert body["migrated_rows"] == 3
    assert body["last_migrated_id"] == 3
    assert {c["heartbeat_period_ms"] for c in body["converted"]} == {
        30_000,
        45_000,
        60_000,
    }


def test_backfill_resumes_after_restart(db_path, settings):
    # First process: migrate 3 rows, then shut down.
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(settings)) as c1:
        r = c1.post("/admin/migration/run", json={"batch_limit": 3})
        assert r.json()["last_migrated_id"] == 3

    # Simulate a restart by building a brand-new app over the same file.
    with TestClient(create_app(settings)) as c2:
        status = c2.get("/admin/migration/status").json()
        assert status["migrated_rows"] == 3
        assert status["remaining_rows"] == 7
        r = c2.post("/admin/migration/run", json={"batch_limit": 4})
        body = r.json()
        assert body["batch_converted"] == 4
        assert body["last_migrated_id"] == 7
        # Finish everything.
        body = c2.post("/admin/migration/run", json={"batch_limit": 100}).json()
        assert body["batch_converted"] == 3
        assert body["done"] is True
        assert body["remaining_rows"] == 0
        # Running again on a finished migration is a harmless no-op.
        again = c2.post("/admin/migration/run", json={"batch_limit": 100}).json()
        assert again["batch_converted"] == 0
        assert again["done"] is True


def test_remaining_endpoint_tracks_count(client):
    assert client.get("/admin/migration/remaining").json() == {
        "remaining_rows": 10,
        "done": False,
    }
    client.post("/admin/migration/run", json={"batch_limit": 6})
    assert client.get("/admin/migration/remaining").json() == {
        "remaining_rows": 4,
        "done": False,
    }


def test_backfill_never_overwrites_saved_period(client, raw_conn):
    # New configurator writes a real ms value on a not-yet-migrated row (id 1).
    saved = client.put(
        "/api/v2/devices/1",
        json={"revision": 1, "heartbeat_period_ms": 33_333, "enabled": True},
    ).json()
    assert saved["heartbeat_period_ms"] == 33_333

    # Run the backfill over everything; the saved row must survive.
    client.post("/admin/migration/run", json={"batch_limit": 100})
    row = raw_conn.execute(
        "SELECT heartbeat_period_ms, heartbeat_period, revision "
        "FROM devices WHERE id = 1"
    ).fetchone()
    assert row[0] == 33_333  # not 30_000
    assert row[1] == 34      # ceil(33333/1000)
    assert row[2] == 2       # real edit bumped revision


def test_pure_unit_conversion_does_not_change_revision(client, raw_conn):
    client.post("/admin/migration/run", json={"batch_limit": 100})
    revisions = [
        r[0]
        for r in raw_conn.execute("SELECT revision FROM devices ORDER BY id")
    ]
    assert revisions == [1] * 10


def test_batch_limit_validation(client):
    r = client.post("/admin/migration/run", json={"batch_limit": 0})
    assert r.status_code == 422
    r = client.post("/admin/migration/run", json={"batch_limit": 10_001})
    assert r.status_code == 422
    # Default body (no limit) still works and uses the configured default.
    r = client.post("/admin/migration/run", json={})
    assert r.status_code == 200
    assert r.json()["batch_converted"] == 3


def test_fresh_database_boots_empty(fresh_client):
    body = fresh_client.get("/admin/migration/status").json()
    assert body["total_rows"] == 0
    assert body["done"] is True
    assert fresh_client.get("/api/v1/devices").json() == []
    assert fresh_client.get("/api/v2/devices").json() == []


class _InterleaveConnection(sqlite3.Connection):
    """Connection that pauses the backfill after its batch SELECT.

    The pause keeps the backfill transaction open while another connection
    performs a configurator save.  With a deferred write transaction this
    raises SQLITE_BUSY_SNAPSHOT on the first UPDATE (HTTP 500); acquiring the
    write lock up front (BEGIN IMMEDIATE) makes the interleave safe.
    """

    def __init__(self, *args, gate: "object", **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._gate = gate

    def execute(self, sql, parameters=()):  # type: ignore[override]
        result = super().execute(sql, parameters)
        if "heartbeat_period_ms IS NULL ORDER BY id LIMIT" in sql:
            self._gate.set()
            threading.Event().wait(0.5)
        return result


def test_save_during_open_backfill_transaction_does_not_500(
    client, monkeypatch, settings
):
    gate = threading.Event()
    real_connect = db._connect

    def spy_connect(path):
        # Open a real production-shaped connection first so WAL/PRAGMAs exist,
        # then serve the spy connection with the same configuration.
        real_connect(path).close()
        conn = _InterleaveConnection(path, timeout=10.0, gate=gate)
        conn.row_factory = sqlite3.Row
        conn.isolation_level = None
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    monkeypatch.setattr(db, "_connect", spy_connect)

    backfill_response = {}

    def backfill_call():
        backfill_response["r"] = client.post(
            "/admin/migration/run", json={"batch_limit": 3}
        )

    worker = threading.Thread(target=backfill_call)
    worker.start()
    try:
        # Wait until the backfill is inside its open transaction, then make a
        # perfectly normal configurator save on a separate connection.
        assert gate.wait(5)
        save = client.put(
            "/api/v2/devices/9",
            json={"revision": 1, "heartbeat_period_ms": 99_000, "enabled": True},
        )
        assert save.status_code == 200, save.text
        assert save.json()["heartbeat_period_ms"] == 99_000
    finally:
        worker.join(timeout=10)

    assert backfill_response["r"].status_code == 200, backfill_response["r"].text
    body = backfill_response["r"].json()
    assert body["batch_converted"] == 3
    assert [c["id"] for c in body["converted"]] == [1, 2, 3]
    assert body["last_migrated_id"] == 3

    # The save and the conversions are both durably visible afterwards.
    with db.get_conn(settings) as conn:
        row = conn.execute(
            "SELECT heartbeat_period_ms, revision FROM devices WHERE id = 9"
        ).fetchone()
        assert tuple(row) == (99_000, 2)
        remaining = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM devices WHERE heartbeat_period_ms IS NULL ORDER BY id"
            )
        ]
        assert remaining == [4, 5, 6, 7, 8, 10]
        checkpoint = conn.execute(
            "SELECT last_migrated_id FROM migration_state WHERE id = 1"
        ).fetchone()[0]
        assert checkpoint == 3


def test_batch_failure_rolls_back_conversions_and_checkpoint(
    settings, monkeypatch
):
    # The app must have performed the additive upgrade on this file first.
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(settings)):
        pass

    real_convert = db.seconds_to_ms
    calls = {"n": 0}

    def flaky_convert(seconds):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated mid-batch failure")
        return real_convert(seconds)

    monkeypatch.setattr(db, "seconds_to_ms", flaky_convert)

    with db.get_conn(settings) as conn:
        with pytest.raises(RuntimeError):
            db.run_backfill_batch(conn, batch_limit=3)

    with db.get_conn(settings) as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS c FROM devices "
            "WHERE heartbeat_period_ms IS NULL"
        ).fetchone()["c"] == 10
        assert conn.execute(
            "SELECT last_migrated_id FROM migration_state WHERE id = 1"
        ).fetchone()[0] == 0
        # The failed transaction left no lock behind.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")

    # Restart over the same file: resume from the last committed checkpoint.
    with TestClient(create_app(settings)) as restarted:
        body = restarted.post(
            "/admin/migration/run", json={"batch_limit": 3}
        ).json()
        assert body["batch_converted"] == 3
        assert body["last_migrated_id"] == 3


def test_converted_lists_only_rows_actually_converted(client, raw_conn):
    # Device 1 already carries a millisecond value: the batch must skip it,
    # preserve its configuration and revision, and omit it from the result.
    saved = client.put(
        "/api/v2/devices/1",
        json={"revision": 1, "heartbeat_period_ms": 33_333, "enabled": True},
    ).json()
    assert saved["revision"] == 2

    body = client.post(
        "/admin/migration/run", json={"batch_limit": 3}
    ).json()
    assert [c["id"] for c in body["converted"]] == [2, 3, 4]
    assert body["batch_converted"] == 3
    row = raw_conn.execute(
        "SELECT heartbeat_period_ms, heartbeat_period, revision "
        "FROM devices WHERE id = 1"
    ).fetchone()
    assert tuple(row) == (33_333, 34, 2)


def test_status_counts_come_from_one_committed_state(client):
    # Every reading must be internally consistent: the two populations always
    # partition the whole table, regardless of interleaved commits.
    for _ in range(25):
        status = client.get("/admin/migration/status").json()
        assert (
            status["migrated_rows"] + status["remaining_rows"]
            == status["total_rows"]
        )
    client.post("/admin/migration/run", json={"batch_limit": 4})
    for _ in range(25):
        status = client.get("/admin/migration/status").json()
        assert (
            status["migrated_rows"] + status["remaining_rows"]
            == status["total_rows"]
        )
        assert status["migrated_rows"] == 4
