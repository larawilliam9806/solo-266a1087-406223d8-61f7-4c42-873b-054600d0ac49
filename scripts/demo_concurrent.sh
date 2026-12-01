#!/usr/bin/env bash
# End-to-end demo of the incident scenario against a running server:
# backfill batches in flight while BOTH configurators keep saving.
#
# Proves that:
#   1. a normal save never turns the running backfill into a 500;
#   2. every /admin/migration/status reading comes from one committed state
#      (migrated_rows + remaining_rows == total_rows always);
#   3. a row that already carries a millisecond value is skipped by the
#      backfill - its saved configuration and revision are preserved;
#   4. the batch result only lists rows actually converted in that batch.
#
# Usage:
#   ./scripts/demo_concurrent.sh
#   BASE_URL=http://127.0.0.1:8000 ./scripts/demo_concurrent.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

post() { curl -sS -X POST "$BASE_URL$1" -H 'Content-Type: application/json' "${@:2}"; }
put()  { curl -sS -X PUT  "$BASE_URL$1" -H 'Content-Type: application/json' "${@:2}"; }
get()  { curl -sS "$BASE_URL$1"; }

c() { printf '\n\033[1;36m$\033[0m %s\n' "$*"; }

c "health check"
get /health

c "status before anything runs (expect 10 total, 0 migrated, 10 remaining)"
get /admin/migration/status | python3 -m json.tool

c "device 1 gets a real ms value BEFORE the backfill reaches it (revision -> 2)"
put /api/v2/devices/1 \
  -d '{"revision": 1, "heartbeat_period_ms": 33333, "enabled": true}' \
  | python3 -m json.tool

c "interleave: backfill batch -> v1 save -> backfill batch -> v2 save"
post /admin/migration/run -d '{"batch_limit": 2}' | python3 -m json.tool
put /api/v1/devices/5 \
  -d '{"revision": 1, "heartbeat_period": 121, "enabled": false}' \
  | python3 -m json.tool
post /admin/migration/run -d '{"batch_limit": 2}' | python3 -m json.tool
put /api/v2/devices/8 \
  -d '{"revision": 1, "heartbeat_period_ms": 299500, "enabled": true}' \
  | python3 -m json.tool

c "hammer phase: parallel batches while the v2 configurator keeps saving"
for i in $(seq 1 8); do
  post /admin/migration/run -d '{"batch_limit": 1}' \
    >"$WORKDIR/batch_$i.json" &
done
for i in $(seq 1 6); do
  seen="$(get /api/v2/devices/3)"
  rev="$(printf '%s' "$seen" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["revision"])')"
  ms="$(printf '%s' "$seen" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["heartbeat_period_ms"])')"
  put /api/v2/devices/3 \
    -d "{\"revision\": $rev, \"heartbeat_period_ms\": $((ms + 1)), \"enabled\": true}" \
    >/dev/null || true
  get /admin/migration/status > "$WORKDIR/status_$i.json"
done
wait

c "every captured status reading must be internally consistent"
python3 - "$WORKDIR" <<'PY'
import glob, json, sys
workdir = sys.argv[1]
files = glob.glob(f"{workdir}/status_*.json") + glob.glob(f"{workdir}/batch_*.json")
bad = [
    (f, d) for f in files
    if (d := json.load(open(f)))["migrated_rows"] + d["remaining_rows"]
    != d["total_rows"]
]
assert not bad, bad
print(f"OK: {len(files)} snapshots all satisfy migrated + remaining == total")
PY

c "finish whatever remains; converted list is empty when nothing is left"
post /admin/migration/run -d '{"batch_limit": 100}' | python3 -m json.tool
post /admin/migration/run -d '{"batch_limit": 100}' | python3 -m json.tool

c "device 1 still holds the saved 33333 ms and revision 2 (backfill skipped it)"
get /api/v2/devices/1 | python3 -m json.tool

c "final status"
get /admin/migration/status | python3 -m json.tool
