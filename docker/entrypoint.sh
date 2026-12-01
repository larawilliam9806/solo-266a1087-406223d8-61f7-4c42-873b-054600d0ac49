#!/bin/sh
# Container entrypoint: on first start, seed /data from the legacy sample
# database shipped in the image. Subsequent restarts keep the existing
# (possibly partially migrated) database so the backfill can resume.
set -eu

DB_PATH="${DB_PATH:-/data/devices.db}"
SAMPLE_DB="/sample/legacy_devices.db"

mkdir -p "$(dirname "$DB_PATH")"

if [ ! -f "$DB_PATH" ]; then
    echo "[entrypoint] no database at $DB_PATH, seeding from legacy sample"
    cp "$SAMPLE_DB" "$DB_PATH"
else
    echo "[entrypoint] reusing existing database at $DB_PATH"
fi

exec uvicorn app.main:app --host 0.0.0.0 --port 8000
