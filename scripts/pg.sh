# Sets PG_BIN, the folder with the Postgres 17 programs. Set it yourself to override. Sourced by the other scripts.
if [ -z "${PG_BIN:-}" ]; then
  for d in /opt/homebrew/opt/postgresql@17/bin /usr/local/opt/postgresql@17/bin /usr/lib/postgresql/17/bin /usr/pgsql-17/bin \
    "$(dirname "$(command -v initdb || echo /none/initdb)")"; do
    if [ -x "$d/initdb" ]; then PG_BIN="$d"; break; fi
  done
fi
if [ ! -x "${PG_BIN:-}/initdb" ]; then
  echo "PostgreSQL 17 was not found. Install it, or set PG_BIN to the folder that contains initdb." >&2
  exit 1
fi
# Postgres refuses to start on macOS without a valid locale.
if [ "$(uname)" = Darwin ]; then export LC_ALL=en_US.UTF-8; fi
