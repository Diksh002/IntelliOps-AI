#!/usr/bin/env sh
# ==============================================================================
# IntelliOps AI — Hardened Backend Container Entrypoint
# ==============================================================================
set -e

# Default data paths to persistent mount
export DATABASE_PATH="${DATABASE_PATH:-/app/data/datascout.db}"
export REPORTS_DIR="${REPORTS_DIR:-/app/data/reports}"

DATA_DIR="$(dirname "$DATABASE_PATH")"
mkdir -p "$DATA_DIR"
mkdir -p "$REPORTS_DIR"

echo "[IntelliOps Backend] Auditing database status at $DATABASE_PATH..."

HEALTH_STATUS=0
python -m data.check_database_health --db "$DATABASE_PATH" || HEALTH_STATUS=$?

if [ "$HEALTH_STATUS" -eq 0 ]; then
    echo "[IntelliOps Backend] Database health check passed (all tables and records present). Preserving persistent records."
elif [ "$HEALTH_STATUS" -eq 2 ]; then
    echo "[IntelliOps Backend] Database is uninitialized or missing required tables."
    echo "[IntelliOps Backend] Running safe idempotent schema initialization..."
    python init_db.py

    if [ "${SEED_DEMO_DATA:-true}" = "true" ]; then
        echo "[IntelliOps Backend] Seeding missing synthetic business demo data..."
        python -m data.generate_business_data --db "$DATABASE_PATH"
    fi
    echo "[IntelliOps Backend] Database initialization complete."
else
    echo "[IntelliOps Backend CRITICAL] Database integrity check failed (corrupted or unreadable)." >&2
    echo "[IntelliOps Backend CRITICAL] Failing closed to prevent data loss. Preserving existing database for operator inspection." >&2
    exit 1
fi

echo "[IntelliOps Backend] Starting application server..."
exec "$@"
