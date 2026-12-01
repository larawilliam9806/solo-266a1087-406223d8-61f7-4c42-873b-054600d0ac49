#!/usr/bin/env bash
# End-to-end API demo.
#
# Talks to a running server (default http://localhost:8000) and walks through:
#   1. legacy v1 reads on an unmigrated database
#   2. batched backfill with remaining-count polling and resume
#   3. stale-revision conflict on both API versions
#   4. old-configurator round-trip save (enabled only, period preserved)
#   5. new-configurator ms write and rounded-up v1 view
#
# Usage:
#   ./scripts/demo.sh                 # against docker compose / local server
#   BASE_URL=http://127.0.0.1:8000 ./scripts/demo.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"

c() { printf '\n\033[1;36m$\033[0m %s\n' "$*"; }
post() { curl -sS -X POST "$BASE_URL$1" -H 'Content-Type: application/json' "${@:2}"; }
put()  { curl -sS -X PUT  "$BASE_URL$1" -H 'Content-Type: application/json' "${@:2}"; }
get()  { curl -sS "$BASE_URL$1"; }

c "health check"
get /health

c "v1 devices (legacy configurator view, whole seconds)"
get /api/v1/devices | python3 -m json.tool

c "v2 devices before migration (ms derived on read, DB still legacy)"
get /api/v2/devices | python3 -m json.tool

c "migration status before backfill"
get /admin/migration/status | python3 -m json.tool

c "backfill batch 1: max 3 rows"
post /admin/migration/run -d '{"batch_limit": 3}' | python3 -m json.tool

c "remaining rows still to migrate"
get /admin/migration/remaining | python3 -m json.tool

c "backfill batch 2: max 3 rows (service stays online the whole time)"
post /admin/migration/run -d '{"batch_limit": 3}' | python3 -m json.tool

c "restart-safe: status keeps the high-water mark"
get /admin/migration/status | python3 -m json.tool

c "v2 edit on device 1: 33333 ms, carrying the revision we saw (1)"
put /api/v2/devices/1 -d '{"revision": 1, "heartbeat_period_ms": 33333, "enabled": true}' \
  | python3 -m json.tool

c "v2 retry with the SAME stale revision -> whole write rejected (409)"
put /api/v2/devices/1 -d '{"revision": 1, "heartbeat_period_ms": 99999, "enabled": true}' \
  -w '\nHTTP %{http_code}\n'

c "v1 sees rounded-up seconds: ceil(33333/1000) = 34 s"
get /api/v1/devices/1 | python3 -m json.tool

c "v1 round-trip save: same 34 s, switch device off -> only enabled changes"
put /api/v1/devices/1 -d '{"revision": 2, "heartbeat_period": 34, "enabled": false}' \
  | python3 -m json.tool

c "v2 confirms the real 33333 ms period and revision 2 were preserved"
get /api/v2/devices/1 | python3 -m json.tool

c "v1 changed seconds: save 42 s with revision 2 -> period overwritten, revision 3"
put /api/v1/devices/1 -d '{"revision": 2, "heartbeat_period": 42, "enabled": true}' \
  | python3 -m json.tool

c "v1 stale revision conflict -> 409, nothing changes"
put /api/v1/devices/1 -d '{"revision": 2, "heartbeat_period": 77, "enabled": false}' \
  -w '\nHTTP %{http_code}\n'

c "finish the remaining backfill (saved 42000 ms is never overwritten)"
post /admin/migration/run -d '{"batch_limit": 100}' | python3 -m json.tool
get /admin/migration/remaining | python3 -m json.tool

c "final state from both APIs"
get /api/v1/devices | python3 -m json.tool
get /api/v2/devices | python3 -m json.tool
