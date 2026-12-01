"""Legacy v1 API: rounded-up seconds, round-trip saves, stale revisions."""


def test_v1_lists_rounded_up_seconds(client):
    # Give device 1 a ms value that is not whole seconds: 33_333 ms -> 34 s.
    client.put(
        "/api/v2/devices/1",
        json={"revision": 1, "heartbeat_period_ms": 33_333, "enabled": True},
    )
    body = client.get("/api/v1/devices").json()
    first = next(d for d in body if d["id"] == 1)
    assert first["heartbeat_period"] == 34
    # An unmigrated row is still readable and shows its original seconds.
    second = next(d for d in body if d["id"] == 2)
    assert second["heartbeat_period"] == 45
    assert second["revision"] == 1


def test_v1_roundtrip_save_only_updates_enabled(client, raw_conn):
    # Device 6: 5 s legacy, not migrated yet.
    before = raw_conn.execute(
        "SELECT heartbeat_period, heartbeat_period_ms, revision, enabled "
        "FROM devices WHERE id = 6"
    ).fetchone()
    assert before[1] is None

    # Old UI reads 5 s, flips enabled off, saves the same period back.
    seen = client.get("/api/v1/devices/6").json()
    r = client.put(
        "/api/v1/devices/6",
        json={
            "revision": seen["revision"],
            "heartbeat_period": seen["heartbeat_period"],
            "enabled": False,
        },
    )
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["enabled"] is False
    # Revision untouched because the period did not change.
    assert after["revision"] == seen["revision"]

    row = raw_conn.execute(
        "SELECT heartbeat_period, heartbeat_period_ms, revision, enabled "
        "FROM devices WHERE id = 6"
    ).fetchone()
    assert row[0] == 5            # seconds column unchanged
    assert row[1] is None         # backfill still pending, no value invented
    assert row[2] == 1            # revision unchanged
    assert row[3] == 0            # only start/stop changed

    # Same rule after migration: rounded 34 s saved back keeps the real ms.
    client.put(
        "/api/v2/devices/1",
        json={"revision": 1, "heartbeat_period_ms": 33_333, "enabled": True},
    )
    client.post("/admin/migration/run", json={"batch_limit": 100})
    seen = client.get("/api/v1/devices/1").json()
    assert seen["heartbeat_period"] == 34
    r = client.put(
        "/api/v1/devices/1",
        json={
            "revision": seen["revision"],
            "heartbeat_period": 34,
            "enabled": False,
        },
    )
    assert r.status_code == 200
    row = raw_conn.execute(
        "SELECT heartbeat_period_ms, revision, enabled FROM devices WHERE id = 1"
    ).fetchone()
    assert row[0] == 33_333       # real period preserved, not 34_000
    assert row[1] == 2            # revision still 2 (only the earlier v2 edit)
    assert row[2] == 0


def test_v1_changed_seconds_overwrites_period_and_bumps_revision(client, raw_conn):
    seen = client.get("/api/v1/devices/1").json()  # 30 s, revision 1
    r = client.put(
        "/api/v1/devices/1",
        json={"revision": seen["revision"], "heartbeat_period": 42,
              "enabled": True},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["heartbeat_period"] == 42
    assert body["revision"] == 2

    row = raw_conn.execute(
        "SELECT heartbeat_period, heartbeat_period_ms, revision "
        "FROM devices WHERE id = 1"
    ).fetchone()
    assert row[0] == 42
    assert row[1] == 42_000       # real period now reflects the new seconds
    assert row[2] == 2

    # v2 immediately sees the new canonical value.
    v2 = client.get("/api/v2/devices/1").json()
    assert v2["heartbeat_period_ms"] == 42_000
    assert v2["revision"] == 2


def test_v1_stale_revision_rejects_entire_write(client, raw_conn):
    r = client.put(
        "/api/v1/devices/1",
        json={"revision": 999, "heartbeat_period": 42, "enabled": False},
    )
    assert r.status_code == 409
    assert "stale" in r.json()["detail"]

    # Nothing changed: enabled still on, revision still 1.
    row = raw_conn.execute(
        "SELECT heartbeat_period, heartbeat_period_ms, revision, enabled "
        "FROM devices WHERE id = 1"
    ).fetchone()
    assert row[0] == 30
    assert row[1] is None
    assert row[2] == 1
    assert row[3] == 1


def test_v1_crud_and_not_found(client):
    r = client.post(
        "/api/v1/devices",
        json={"name": "new-legacy-node", "heartbeat_period": 15, "enabled": True},
    )
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["heartbeat_period"] == 15
    assert created["revision"] == 1

    # v2 can read the v1-created row in ms even before backfill.
    v2 = client.get(f"/api/v2/devices/{created['id']}").json()
    assert v2["heartbeat_period_ms"] == 15_000

    assert client.get("/api/v1/devices/9999").status_code == 404
    assert (
        client.put(
            "/api/v1/devices/9999",
            json={"revision": 1, "heartbeat_period": 10, "enabled": True},
        ).status_code
        == 404
    )

    # Duplicate name conflicts.
    r = client.post(
        "/api/v1/devices",
        json={"name": "new-legacy-node", "heartbeat_period": 15},
    )
    assert r.status_code == 409


def test_v1_validation_rejects_bad_periods(client):
    r = client.post(
        "/api/v1/devices", json={"name": "x", "heartbeat_period": 0}
    )
    assert r.status_code == 422
    r = client.put(
        "/api/v1/devices/1",
        json={"revision": 1, "heartbeat_period": -5, "enabled": True},
    )
    assert r.status_code == 422
