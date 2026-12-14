#!/usr/bin/env bash
# Read-only health check: is this verify run worth driving?
# Usage: doctor.sh [run-id]   (default: .verify-moldy/current). Exit 0 = healthy.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

RUN_DIR="$(resolve_run_dir "${1:-}")" || exit 2
load_state "$RUN_DIR" || exit 2

fail=0
check() {
  local label="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    printf '  ok    %s\n' "$label"
  else
    printf '  FAIL  %s\n' "$label"
    fail=1
  fi
}
port_owned_by_group() {
  # the listener on $1 must belong to process group $2 (a run we started)
  local pid
  for pid in $(lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null); do
    [[ "$(ps -o pgid= -p "$pid" | tr -d ' ')" == "$2" ]] && return 0
  done
  return 1
}
seed_ready() {
  [[ -f "$WORK/pgpass" && ! -L "$WORK/pgpass" ]] || return 1
  env -i "PATH=$PATH" "PYTHONPATH=$VERIFY_REPO/backend" MOLDY_DISABLE_ENV_FILE=true \
    "PGPASSFILE=$WORK/pgpass" "PGPORT=$PG_PORT" "PG_DATA=$PG_DATA" \
    "USER_EMAIL=$USER_EMAIL" "USER_PASSWORD=$USER_PASSWORD" \
    "$VERIFY_REPO/backend/.venv/bin/python" - <<'PYTHON'
import os
import psycopg
from app.auth.password import verify_password

with psycopg.connect(
    host="127.0.0.1", user="moldy", dbname="moldy", connect_timeout=5,
    options="-c default_transaction_read_only=on",
) as db:
    if db.execute("SHOW data_directory").fetchone()[0] != os.environ["PG_DATA"]:
        raise SystemExit(1)
    user = db.execute(
        "SELECT hashed_password FROM users WHERE email = %s AND is_active AND is_super_user",
        (os.environ["USER_EMAIL"],),
    ).fetchone()
    if not user or not verify_password(os.environ["USER_PASSWORD"], user[0]):
        raise SystemExit(1)
    model = db.execute(
        "SELECT 1 FROM models WHERE provider = 'e2e_scripted' AND model_name = 'document-artifact-scripted'"
    ).fetchone()
    if not model:
        raise SystemExit(1)
PYTHON
}

echo "verify-moldy doctor: run $RUN_ID (rev $GIT_REV)"
if [[ -f "$RUN_DIR/CLEANED" ]]; then
  echo "  FAIL  run was already cleaned up — start a new one with up.sh"
  exit 1
fi
check "postgres cluster $PG_DATA running" "$PG_BIN/pg_ctl" -D "$PG_DATA" status
check "postgres accepting on 127.0.0.1:$PG_PORT" "$PG_BIN/pg_isready" -h 127.0.0.1 -p "$PG_PORT" -U moldy -d moldy
check "Portless process group" owned_group "$PROXY_PGID" "${PROXY_STARTED:-}"
check "Portless listener owned by this run" port_owned_by_group "$PROXY_PORT" "$PROXY_PGID"
check "general worker" owned_group "$WORKER_PGID" "${WORKER_STARTED:-}"
check "conversation worker" owned_group "$RUN_WORKER_PGID" "${RUN_WORKER_STARTED:-}"
check "backend process group $BACKEND_PGID alive" owned_group "$BACKEND_PGID" "${BACKEND_STARTED:-}"
check "backend port $BACKEND_PORT owned by our process" port_owned_by_group "$BACKEND_PORT" "$BACKEND_PGID"
check "GET $API_URL/api/health" curl --cacert "$WORK/tls/ca.crt" -fsS "$API_URL/api/health"
check "private DB, seed credentials and scripted model" seed_ready
check "frontend process group $FRONTEND_PGID alive" owned_group "$FRONTEND_PGID" "${FRONTEND_STARTED:-}"
check "frontend port $FRONTEND_PORT owned by our process" port_owned_by_group "$FRONTEND_PORT" "$FRONTEND_PGID"
check "GET $APP_URL/login" curl --cacert "$WORK/tls/ca.crt" -fsS -o /dev/null "$APP_URL/login"
check "repo HEAD still $GIT_REV" test "$(git -C "$VERIFY_REPO" rev-parse --short HEAD)" = "$GIT_REV"

if ((fail)); then
  echo "unhealthy — see $RUN_DIR/logs/*.log"
  exit 1
fi
echo "healthy: $APP_URL"
