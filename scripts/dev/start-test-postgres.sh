#!/usr/bin/env bash
# Start a throwaway local PostgreSQL for backend tests (development only).
# Uses the PostgreSQL binaries installed on this machine; data lives in a temp
# directory and is safe to delete. Never point tests at a shared database:
# the test suite drops and recreates the schema.
#
#   eval "$(scripts/dev/start-test-postgres.sh)"     # exports SOC_TEST_DATABASE_URL
set -euo pipefail

PGBIN="${PGBIN:-$(dirname "$(ls /usr/lib/postgresql/*/bin/initdb 2>/dev/null | sort -V | tail -1)")}"
PORT="${SOC_TEST_PG_PORT:-54329}"
DIR="${SOC_TEST_PG_DIR:-${TMPDIR:-/tmp}/soc-test-pg}"
RUNAS=""
if [ "$(id -u)" = "0" ]; then RUNAS="runuser -u postgres --"; fi   # postgres refuses to run as root

if ! $RUNAS "$PGBIN/pg_isready" -q -h 127.0.0.1 -p "$PORT"; then
  if [ ! -s "$DIR/data/PG_VERSION" ]; then
    mkdir -p "$DIR"
    if [ -n "$RUNAS" ]; then chown postgres "$DIR"; fi
    $RUNAS "$PGBIN/initdb" -D "$DIR/data" -U soc_test --auth=trust -E UTF8 >/dev/null
  fi
  $RUNAS "$PGBIN/pg_ctl" -D "$DIR/data" -l "$DIR/log" -w \
    -o "-p $PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories=$DIR -c fsync=off" start >/dev/null
  $RUNAS "$PGBIN/createdb" -h 127.0.0.1 -p "$PORT" -U soc_test soc_test 2>/dev/null || true
fi
echo "export SOC_TEST_DATABASE_URL=postgresql+psycopg://soc_test@127.0.0.1:$PORT/soc_test"
