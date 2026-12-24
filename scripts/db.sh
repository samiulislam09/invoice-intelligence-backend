#!/usr/bin/env bash
# Start, stop or check the project's own Postgres cluster.
set -euo pipefail
export LC_ALL=en_US.UTF-8  # Postgres refuses to start on macOS without a valid locale
cd "$(dirname "$0")/.."
PG_BIN="${PG_BIN:-$(dirname "$(command -v pg_ctl || echo /usr/local/opt/postgresql@17/bin/pg_ctl)")}"
case "${1:-}" in
  start) "$PG_BIN/pg_ctl" -D .data/pg status > /dev/null || "$PG_BIN/pg_ctl" -D .data/pg -l .data/pg.log -w start ;;
  stop|status) "$PG_BIN/pg_ctl" -D .data/pg "$1" ;;
  *) echo "usage: db.sh start|stop|status"; exit 1 ;;
esac
