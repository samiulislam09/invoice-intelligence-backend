#!/usr/bin/env bash
# Start, stop or check the project's own Postgres cluster.
set -euo pipefail
cd "$(dirname "$0")/.."
. ./scripts/pg.sh
case "${1:-}" in
  start) "$PG_BIN/pg_ctl" -D .data/pg status > /dev/null || "$PG_BIN/pg_ctl" -D .data/pg -l .data/pg.log -w start ;;
  stop|status) "$PG_BIN/pg_ctl" -D .data/pg "$1" ;;
  *) echo "usage: db.sh start|stop|status"; exit 1 ;;
esac
