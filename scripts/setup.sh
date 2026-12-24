#!/usr/bin/env bash
# One-time setup: Python packages, OCR model, .env with random secrets, and a private
# Postgres cluster in .data/pg on port 5433, or DB_PORT (your default Postgres is not touched).
set -euo pipefail
cd "$(dirname "$0")/.."
[ "${SKIP_LOCAL_DB:-}" = 1 ] || . ./scripts/pg.sh
mkdir -p .data/files .data/tessdata .data/models

uv sync

MODEL=.data/tessdata/eng.traineddata
if [ ! -s "$MODEL" ]; then
  curl -fsSL -o "$MODEL.tmp" https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/eng.traineddata
  mv "$MODEL.tmp" "$MODEL"
fi

if [ ! -f .env ]; then
  DB_PASSWORD=$(openssl rand -hex 16)
  sed -e "s/docintel:change-me/docintel:$DB_PASSWORD/" -e "s/:5433/:${DB_PORT:-5433}/" -e "s/^API_KEY=.*/API_KEY=$(openssl rand -hex 24)/" \
    .env.example > .env
  chmod 600 .env
fi

if [ "${SKIP_LOCAL_DB:-}" != 1 ]; then
  DB_PASSWORD=$(sed -n 's/^DATABASE_URL=.*docintel:\([^@]*\)@.*/\1/p' .env)
  PORT=$(sed -n 's/^DATABASE_URL=.*:\([0-9]*\)\/.*/\1/p' .env)
  if [ ! -d .data/pg ]; then
    PWFILE=$(mktemp); printf '%s' "$DB_PASSWORD" > "$PWFILE"
    "$PG_BIN/initdb" -D .data/pg -U docintel --auth=scram-sha-256 --pwfile="$PWFILE" -E UTF8 --locale=C > /dev/null
    rm -f "$PWFILE"
    printf "port = %s\nlisten_addresses = '127.0.0.1'\nunix_socket_directories = ''\nshared_buffers = 256MB\n" \
      "$PORT" >> .data/pg/postgresql.conf
  fi
  ./scripts/db.sh start
  export PGPASSWORD="$DB_PASSWORD"
  for db in docintel docintel_test; do
    "$PG_BIN/psql" -h 127.0.0.1 -p $PORT -U docintel -d postgres -tAc \
      "SELECT 1 FROM pg_database WHERE datname='$db'" | grep -q 1 ||
      "$PG_BIN/createdb" -h 127.0.0.1 -p $PORT -U docintel "$db"
  done
fi

uv run python -c "from app.db import migrate; migrate()"
uv run python -c "
from fastembed import TextEmbedding
from app.config import settings
TextEmbedding(settings.embedding_model, cache_dir=str(settings.models_dir))"
echo "Setup complete."
