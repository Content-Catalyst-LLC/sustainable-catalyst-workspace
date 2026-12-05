#!/usr/bin/env bash
# SC-RI-01 disposable local Library integration environment.
#   env.sh up      start a throwaway PostgreSQL clone of the LOCAL Library dev DB, populate library_citations with the
#                  Library's own B1-B3 producer (populate.py), and run the real Library backend (B4 route) on :18497
#   env.sh status  show what is running
#   env.sh down    stop the backend and remove the container and its data
# Requires: LIB_SRC (Library worktree with the B1-B4 code), LIB_PY (its Python), LOCAL_DB_URL (local dev Library DB, read only),
#           LIB_ENV_FROM_PID (optional: copy SC_LIBRARY_* settings from a running local Library backend; values never printed).
# Everything binds to 127.0.0.1. Never point this at a production database; populate.py refuses non-localhost URLs.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NAME=sc-ri01-libpg PORT=55497 API=18497 PW=local-only-disposable
URL="postgresql://sc_library:${PW}@127.0.0.1:${PORT}/sc_library"
STATE="${TMPDIR:-/tmp}/sc-ri01-libenv"; mkdir -p "$STATE"
case "${1:-}" in
up)
  : "${LIB_SRC:?}" "${LIB_PY:?}" "${LOCAL_DB_URL:?}"
  case "$LOCAL_DB_URL" in *@127.0.0.1:*|*@localhost:*) ;; *) echo "LOCAL_DB_URL must be a localhost database" >&2; exit 2;; esac
  docker run -d --name "$NAME" --label sc-ri01=disposable -e POSTGRES_USER=sc_library -e POSTGRES_PASSWORD="$PW" \
    -e POSTGRES_DB=sc_library -p "127.0.0.1:${PORT}:5432" postgres:16-alpine >/dev/null
  until docker exec "$NAME" pg_isready -U sc_library >/dev/null 2>&1; do sleep 1; done; sleep 2
  pg_dump --encoding=UTF8 --no-owner --no-privileges "$LOCAL_DB_URL" | docker exec -i "$NAME" psql -q -U sc_library -d sc_library >/dev/null
  docker exec "$NAME" psql -q -U sc_library -d sc_library -c "TRUNCATE library_citations RESTART IDENTITY" >/dev/null
  if [ -n "${LIB_ENV_FROM_PID:-}" ]; then eval "$(ps eww -p "$LIB_ENV_FROM_PID" | tr ' ' '\n' | grep -E '^SC_LIBRARY_[A-Z_]+=' | sed 's/^/export /')"; fi
  export DATABASE_URL="$URL"
  (cd "$LIB_SRC" && "$LIB_PY" "$HERE/populate.py" --library-backend "$LIB_SRC" > "$STATE/populate.json")
  (cd "$LIB_SRC" && nohup "$LIB_PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$API" > "$STATE/backend.log" 2>&1 & echo $! > "$STATE/backend.pid")
  sleep 5; cat "$STATE/populate.json"; echo "Library B4 API: http://localhost:${API}/api/library/v1/citations";;
status)
  docker ps --filter label=sc-ri01=disposable --format '{{.Names}} {{.Status}} {{.Ports}}'
  [ -f "$STATE/backend.pid" ] && ps -p "$(cat "$STATE/backend.pid")" -o pid=,command= || true
  curl -fsS "http://localhost:${API}/api/library/v1/citations?limit=1" | python3 -c 'import json,sys;print(json.load(sys.stdin)["corpus"])' || true;;
down)
  [ -f "$STATE/backend.pid" ] && kill "$(cat "$STATE/backend.pid")" 2>/dev/null || true
  pkill -f "uvicorn app.main:app --host 127.0.0.1 --port ${API}" 2>/dev/null || true
  docker rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$STATE"; echo "removed";;
*) echo "usage: $0 up|status|down" >&2; exit 2;;
esac
