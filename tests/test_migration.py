"""Backfill mechanics: additive schema, batching, resume, no clobber."""
from __future__ import annotations

import sqlite3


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
