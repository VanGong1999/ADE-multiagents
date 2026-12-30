#!/usr/bin/env bash
# Project-owned PostgreSQL 16 (ADR-0006): Unix socket only, no TCP listener.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BIN="${OMNIOCR_PG_BIN:-$ROOT/.tools/pg/venv/lib/python3.12/site-packages/pgserver/pginstall/bin}"
DATA="$ROOT/var/pg/data"
SOCK="$ROOT/var/pg/sock"
LOG="$ROOT/var/pg/postgres.log"

case "${1:-status}" in
  init)
    mkdir -p "$SOCK"
    if [ ! -f "$DATA/PG_VERSION" ]; then
      "$BIN/initdb" -D "$DATA" -U omniocr_owner --auth-host=reject --auth-local=trust --encoding=UTF8 --locale=C >/dev/null
      cat >> "$DATA/postgresql.conf" <<CONF
listen_addresses = ''
unix_socket_directories = '$SOCK'
unix_socket_permissions = 0700
max_connections = 40
shared_buffers = 128MB
fsync = on
CONF
      printf 'local all all trust\n' > "$DATA/pg_hba.conf"
    fi
    ;;
  start)
    "$0" init
    "$BIN/pg_ctl" -D "$DATA" -l "$LOG" -w start >/dev/null
    "$BIN/psql" -X -h "$SOCK" -U omniocr_owner -d postgres -v ON_ERROR_STOP=1 -q <<'SQL'
SELECT 'CREATE DATABASE omniocr' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='omniocr')\gexec
DO $$BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='omniocr_app') THEN
    CREATE ROLE omniocr_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END$$;
SQL
    echo "postgresql+psycopg://omniocr_owner@/omniocr?host=$SOCK"
    ;;
  stop)
    [ -f "$DATA/postmaster.pid" ] && "$BIN/pg_ctl" -D "$DATA" -m fast -w stop >/dev/null || true
    ;;
  status)
    "$BIN/pg_ctl" -D "$DATA" status || true
    ;;
  *) echo "usage: $0 {init|start|stop|status}" >&2; exit 2;;
esac
