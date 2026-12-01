"""Concurrency: backfill running while both configurators keep writing."""
from __future__ import annotations

import threading


def test_concurrent_backfill_and_writes(client):
    # Backfill everything first so the v1 rounded view is stable; the
    # migration thread below then only exercises no-op batches while the
    # two configurators hammer the same rows.
    client.post("/admin/migration/run", json={"batch_limit": 100})
    assert client.get("/admin/migration/remaining").json()["done"] is True

    errors: list[Exception] = []
    stop = threading.Event()

    def migration_loop() -> None:
        try:
            while not stop.is_set():
                r = client.post("/admin/migration/run", json={"batch_limit": 2})
                if r.status_code != 200:
                    raise AssertionError(f"migration call failed: {r.status_code}")
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    worker = threading.Thread(target=migration_loop)
    worker.start()

    v2_success = 0
    v1_success = 0
    try:
        # New configurator: read-modify-write on device 1, retrying 409s.
        for _ in range(40):
            seen = client.get("/api/v2/devices/1").json()
            r = client.put(
                "/api/v2/devices/1",
                json={
                    "revision": seen["revision"],
                    "heartbeat_period_ms": seen["heartbeat_period_ms"] + 1,
                    "enabled": True,
                },
            )
            assert r.status_code in (200, 409), r.text
            if r.status_code == 200:
                v2_success += 1

        # Old configurator: same read-modify-write pattern in seconds.
        for _ in range(30):
            seen = client.get("/api/v1/devices/2").json()
            r = client.put(
                "/api/v1/devices/2",
                json={
                    "revision": seen["revision"],
                    "heartbeat_period": seen["heartbeat_period"] + 1,
                    "enabled": bool(v1_success % 2),
                },
            )
            assert r.status_code in (200, 409), r.text
            if r.status_code == 200:
                v1_success += 1
    finally:
        stop.set()
        worker.join(timeout=10)

    assert not errors
    assert v2_success > 0
    assert v1_success > 0

    # Every accepted write bumped the revision exactly once; no lost updates.
    d1 = client.get("/api/v2/devices/1").json()
    assert d1["revision"] == 1 + v2_success
    assert d1["heartbeat_period_ms"] == 30_000 + v2_success

    d2 = client.get("/api/v1/devices/2").json()
    assert d2["revision"] == 1 + v1_success

    # Migration still reports complete and all rows remain readable.
    status = client.get("/admin/migration/status").json()
    assert status["done"] is True
    assert status["total_rows"] == 10


def test_backfill_in_progress_with_concurrent_configurator_saves(client):
    """The originally reported incident: saving while a batch is running.

    Nothing is pre-migrated here, so every batch has real work to do while
    v1 and v2 keep saving.  No call may fail with 500, every status reading
    must be internally consistent, and the migration must still finish.
    """
    errors: list[Exception] = []
    stop = threading.Event()

    def backfill_loop() -> None:
        try:
            while not stop.is_set():
                r = client.post(
                    "/admin/migration/run", json={"batch_limit": 2}
                )
                if r.status_code != 200:
                    errors.append(
                        AssertionError(f"backfill {r.status_code}: {r.text}")
                    )
                    return
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    def status_loop() -> None:
        try:
            while not stop.is_set():
                body = client.get("/admin/migration/status").json()
                if (
                    body["migrated_rows"] + body["remaining_rows"]
                    != body["total_rows"]
                ):
                    errors.append(
                        AssertionError(f"inconsistent progress: {body}")
                    )
                    return
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    workers = [
        threading.Thread(target=backfill_loop),
        threading.Thread(target=status_loop),
    ]
    for worker in workers:
        worker.start()

    v2_success = 0
    v1_success = 0
    try:
        # New configurator: read-modify-write on device 1, retrying 409s.
        for _ in range(30):
            seen = client.get("/api/v2/devices/1").json()
            r = client.put(
                "/api/v2/devices/1",
                json={
                    "revision": seen["revision"],
                    "heartbeat_period_ms": seen["heartbeat_period_ms"] + 1,
                    "enabled": True,
                },
            )
            assert r.status_code in (200, 409), r.text
            if r.status_code == 200:
                v2_success += 1

        # Old configurator: same pattern in seconds on device 2.
        for _ in range(30):
            seen = client.get("/api/v1/devices/2").json()
            r = client.put(
                "/api/v1/devices/2",
                json={
                    "revision": seen["revision"],
                    "heartbeat_period": seen["heartbeat_period"] + 1,
                    "enabled": True,
                },
            )
            assert r.status_code in (200, 409), r.text
            if r.status_code == 200:
                v1_success += 1
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=10)

    assert not errors
    assert v2_success > 0
    assert v1_success > 0

    # Drain whatever the backfill has not reached yet.
    final = client.post(
        "/admin/migration/run", json={"batch_limit": 100}
    ).json()
    assert final["done"] is True
    assert final["remaining_rows"] == 0

    # Revisions only moved on rows the configurators actually edited.
    d1 = client.get("/api/v2/devices/1").json()
    assert d1["revision"] == 1 + v2_success
    d2 = client.get("/api/v1/devices/2").json()
    assert d2["revision"] == 1 + v1_success
    other_revisions = {
        d["id"]: d["revision"]
        for d in client.get("/api/v2/devices").json()
        if d["id"] not in (1, 2)
    }
    assert all(rev == 1 for rev in other_revisions.values())
