"""New v2 API: millisecond reads/writes and optimistic locking."""


def test_v2_reads_legacy_rows_as_ms(client):
    # Unmigrated rows are converted on read (no mutation in the DB).
    body = client.get("/api/v2/devices").json()
    by_id = {d["id"]: d for d in body}
    assert by_id[1]["heartbeat_period_ms"] == 30_000
    assert by_id[8]["heartbeat_period_ms"] == 300_000
    assert all(d["revision"] == 1 for d in body)


def test_v2_write_uses_ms_and_bumps_revision(client, raw_conn):
    r = client.put(
        "/api/v2/devices/2",
        json={"revision": 1, "heartbeat_period_ms": 45_500, "enabled": True},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["heartbeat_period_ms"] == 45_500
    assert body["revision"] == 2

    # Legacy seconds column tracks the rounded-up value.
    row = raw_conn.execute(
        "SELECT heartbeat_period, heartbeat_period_ms, revision "
        "FROM devices WHERE id = 2"
    ).fetchone()
    assert row[0] == 46              # ceil(45.5 s)
    assert row[1] == 45_500
    assert row[2] == 2

    # v1 sees the rounded-up seconds.
    v1 = client.get("/api/v1/devices/2").json()
    assert v1["heartbeat_period"] == 46
    assert v1["revision"] == 2


def test_v2_stale_revision_rejects_entire_write(client, raw_conn):
    ok = client.put(
        "/api/v2/devices/3",
        json={"revision": 1, "heartbeat_period_ms": 61_000, "enabled": False},
    )
    assert ok.status_code == 200
    assert ok.json()["revision"] == 2

    stale = client.put(
        "/api/v2/devices/3",
        json={"revision": 1, "heartbeat_period_ms": 99_000, "enabled": True},
    )
    assert stale.status_code == 409

    row = raw_conn.execute(
        "SELECT heartbeat_period_ms, enabled, revision FROM devices WHERE id = 3"
    ).fetchone()
    assert row[0] == 61_000          # stale write had no effect
    assert row[1] == 0
    assert row[2] == 2


def test_v2_create_and_404(client):
    r = client.post(
        "/api/v2/devices",
        json={"name": "ms-node", "heartbeat_period_ms": 1250, "enabled": True},
    )
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["heartbeat_period_ms"] == 1250
    assert created["revision"] == 1

    # v1 rounds 1.25 s up to 2 s.
    v1 = client.get(f"/api/v1/devices/{created['id']}").json()
    assert v1["heartbeat_period"] == 2

    assert client.get("/api/v2/devices/9999").status_code == 404
    assert (
        client.put(
            "/api/v2/devices/9999",
            json={"revision": 1, "heartbeat_period_ms": 1000, "enabled": True},
        ).status_code
        == 404
    )


def test_v2_validation(client):
    r = client.post(
        "/api/v2/devices", json={"name": "x", "heartbeat_period_ms": 0}
    )
    assert r.status_code == 422
    r = client.put(
        "/api/v2/devices/1",
        json={"revision": 1, "heartbeat_period_ms": 24 * 3600 * 1000 + 1,
              "enabled": True},
    )
    assert r.status_code == 422


def test_both_versions_work_throughout_migration(client):
    # Halfway through the backfill both APIs must still read/write every row.
    client.post("/admin/migration/run", json={"batch_limit": 5})

    v1_rows = {d["id"]: d for d in client.get("/api/v1/devices").json()}
    v2_rows = {d["id"]: d for d in client.get("/api/v2/devices").json()}
    assert len(v1_rows) == len(v2_rows) == 10
    for device_id, v1 in v1_rows.items():
        v2 = v2_rows[device_id]
        assert v1["revision"] == v2["revision"]
        assert v1["enabled"] == v2["enabled"]

    # Writes on both APIs succeed mid-migration.
    assert (
        client.put(
            "/api/v1/devices/6",
            json={"revision": 1, "heartbeat_period": 9, "enabled": False},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/v2/devices/7",
            json={"revision": 1, "heartbeat_period_ms": 17_250, "enabled": True},
        ).status_code
        == 200
    )

    # Finish migration; nothing is lost and the old API still works.
    client.post("/admin/migration/run", json={"batch_limit": 100})
    status = client.get("/admin/migration/status").json()
    assert status["done"] is True

    v1 = client.get("/api/v1/devices/6").json()
    assert v1["heartbeat_period"] == 9
    v2 = client.get("/api/v2/devices/6").json()
    assert v2["heartbeat_period_ms"] == 9_000

    v1 = client.get("/api/v1/devices/7").json()
    assert v1["heartbeat_period"] == 18   # ceil(17.25)
    v2 = client.get("/api/v2/devices/7").json()
    assert v2["heartbeat_period_ms"] == 17_250
