#!/usr/bin/env bash
# Run the database, API (http://127.0.0.1:8000) and workers. Ctrl+C stops the API and workers.
set -euo pipefail
cd "$(dirname "$0")/.."
[ "${SKIP_LOCAL_DB:-}" = 1 ] || ./scripts/db.sh start > /dev/null
.venv/bin/python -m app.worker & WORKER=$!
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8000}" --no-access-log & API=$!
trap 'kill -TERM $API $WORKER 2> /dev/null; wait || true' EXIT
trap 'exit 0' INT TERM
wait $API
