#!/usr/bin/env bash
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

umask 077
PYTHON="$VERIFY_REPO/backend/.venv/bin/python"
FIXTURE_LOCALE="${E2E_FIXTURE_LOCALE:-ko}"
case "$FIXTURE_LOCALE" in
  ko|en) USER_NAME="$(node -p 'require(process.argv[1])[process.argv[2]].user' "$VERIFY_REPO/backend/app/seed/e2e_examples.json" "$FIXTURE_LOCALE")" ;;
  *) echo "E2E_FIXTURE_LOCALE must be ko or en" >&2; exit 64 ;;
esac

RUN_ID="${VERIFY_RUN_ID:-$(date +%Y%m%d-%H%M%S)-$RANDOM}"
validate_run_id "$RUN_ID"
RUN_DIR="$VERIFY_ROOT/runs/$RUN_ID"
mkdir -p "$VERIFY_ROOT/runs"
mkdir "$RUN_DIR"
mkdir -p "$RUN_DIR"/{logs,evidence}
: >"$RUN_DIR/state.env"
chmod 600 "$RUN_DIR/state.env"

state_set "$RUN_DIR" RUN_ID "$RUN_ID"
state_set "$RUN_DIR" RUN_DIR "$RUN_DIR"
on_exit() {
  local rc=$?
  if ((rc)); then
    echo "verify-moldy: launch failed. Logs: $RUN_DIR/logs" >&2
    bash "$VERIFY_SKILL_DIR/scripts/down.sh" "$RUN_ID" || echo "Cleanup failed for $RUN_ID" >&2
  fi
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

read -r BACKEND_PORT FRONTEND_PORT PG_PORT PROXY_PORT < <("$PYTHON" -c '
import socket
sockets = [socket.socket() for _ in range(4)]
for sock in sockets:
    sock.bind(("127.0.0.1", 0))
print(*(s.getsockname()[1] for s in sockets))
')
PG_DB=moldy
RUNNER=("$PYTHON")
if [[ "${VERIFY_SKILL_EVALUATION:-0}" == 1 ]]; then
  [[ "${VERIFY_SKILL_REPLAY:-0}" != 1 && "${COMPOSE_PROJECT_NAME:-}" =~ ^moldy-sandbox-test-[a-f0-9]{16}$ &&
      "${SKILL_SANDBOX_IMAGE:-}" =~ ^sha256:[a-f0-9]{64}$ &&
      "${SKILL_SANDBOX_DOMAIN:-}" =~ ^127\.0\.0\.1:[0-9]+$ && -n "${SKILL_SANDBOX_API_KEY:-}" ]] ||
    { echo "Use scripts/skill-evaluation.sh with its own OpenSandbox." >&2; exit 1; }
  PG_DB=moldy_skill_evaluation
  RUNNER+=(-m tests.skill_intake.evaluation_replay)
elif [[ "${VERIFY_SKILL_REPLAY:-0}" == 1 ]]; then
  BACKEND_PORT="${VERIFY_BACKEND_PORT:-$BACKEND_PORT}"
  FRONTEND_PORT="${VERIFY_FRONTEND_PORT:-$FRONTEND_PORT}"
  PG_DB=moldy_abcd_b
  RUNNER+=(-m tests.skill_replay)
fi
state_set "$RUN_DIR" PG_DB "$PG_DB"
HOSTNAME_VERIFY="verify-$("$PYTHON" -c 'import secrets; print(secrets.token_hex(12))').moldy.localhost"
APP_URL="https://$HOSTNAME_VERIFY:$PROXY_PORT"
WORK="$RUN_DIR/.moldy-test-run.verify"
mkdir "$WORK"
"$PYTHON" "$VERIFY_REPO/scripts/prepare-isolated-run.py" "$WORK" "$VERIFY_REPO"
(cd "$VERIFY_REPO/scripts" && "$PYTHON" -c 'from e2e_protected_browser import issue_certificates
from pathlib import Path
import sys
issue_certificates(Path(sys.argv[1]), sys.argv[2])' "$WORK/tls" "$HOSTNAME_VERIFY")

PG_BIN="${VERIFY_PG_BIN:-/opt/homebrew/opt/postgresql@16/bin}"
[[ -x "$PG_BIN/initdb" ]] || { echo "verify-moldy: no initdb in $PG_BIN (brew install postgresql@16, or set VERIFY_PG_BIN)" >&2; exit 1; }
PG_DATA="$RUN_DIR/pg"
PG_PASSWORD="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
USER_EMAIL="seoyun.kim@example.com"
USER_PASSWORD="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')"
state_set "$RUN_DIR" PG_BIN "$PG_BIN"
state_set "$RUN_DIR" PG_DATA "$PG_DATA"
state_set "$RUN_DIR" PG_PORT "$PG_PORT"
state_set "$RUN_DIR" BACKEND_PORT "$BACKEND_PORT"
state_set "$RUN_DIR" FRONTEND_PORT "$FRONTEND_PORT"
state_set "$RUN_DIR" API_URL "$APP_URL"
state_set "$RUN_DIR" APP_URL "$APP_URL"
state_set "$RUN_DIR" PROXY_PORT "$PROXY_PORT"
state_set "$RUN_DIR" WORK "$WORK"
state_set "$RUN_DIR" USER_EMAIL "$USER_EMAIL"
state_set "$RUN_DIR" USER_PASSWORD "$USER_PASSWORD"
state_set "$RUN_DIR" USER_NAME "$USER_NAME"
state_set "$RUN_DIR" FIXTURE_LOCALE "$FIXTURE_LOCALE"
state_set "$RUN_DIR" GIT_REV "$(git -C "$VERIFY_REPO" rev-parse --short HEAD)"
SKILL_INSPECTOR_IMAGE="$(local_image skill-inspector/local-image.id)"
if [[ "$PG_DB" == moldy_skill_evaluation ]]; then
  [[ -n "$SKILL_INSPECTOR_IMAGE" ]] ||
    { echo "Prepare the skill inspector first. See docs/e2e-coverage.md#images" >&2; exit 1; }
else
  SKILL_SANDBOX_IMAGE="$(local_image skill-sandbox/e2e-image.id)"
fi
state_set "$RUN_DIR" SKILL_SANDBOX_IMAGE "$SKILL_SANDBOX_IMAGE"
state_set "$RUN_DIR" SKILL_INSPECTOR_IMAGE "$SKILL_INSPECTOR_IMAGE"

echo "[1/4] postgres cluster $PG_DATA :$PG_PORT"
PWFILE="$RUN_DIR/.pwfile"
printf '%s\n' "$PG_PASSWORD" >"$PWFILE"
LC_ALL=en_US.UTF-8 "$PG_BIN/initdb" -D "$PG_DATA" -U moldy -E UTF8 --locale=en_US.UTF-8 \
  --auth-host=scram-sha-256 --auth-local=reject --pwfile="$PWFILE" >"$RUN_DIR/logs/initdb.log" 2>&1
rm -f "$PWFILE"
LC_ALL=en_US.UTF-8 "$PG_BIN/pg_ctl" -D "$PG_DATA" -l "$RUN_DIR/logs/postgres.log" -w -t 60 \
  -o "-p $PG_PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories=''" start \
  >"$RUN_DIR/logs/pg_ctl.log" 2>&1
export PGPASSWORD="$PG_PASSWORD"
wait_until 60 "postgres TCP" "$PG_BIN/pg_isready" -h 127.0.0.1 -p "$PG_PORT" -U moldy -d postgres
"$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U moldy "$PG_DB"
printf '127.0.0.1:%s:%s:moldy:%s\n' "$PG_PORT" "$PG_DB" "$PG_PASSWORD" >"$WORK/pgpass"
unset PGPASSWORD
DB_ASYNC="postgresql+asyncpg://moldy:$PG_PASSWORD@127.0.0.1:$PG_PORT/$PG_DB"
DB_SYNC="postgresql://moldy:$PG_PASSWORD@127.0.0.1:$PG_PORT/$PG_DB"

BACKEND_ENV=(
  env -i
  "PATH=$PATH" "HOME=$HOME" "TMPDIR=${TMPDIR:-/tmp}" "LANG=${LANG:-en_US.UTF-8}"
  MOLDY_DISABLE_ENV_FILE=true PYTHON_DOTENV_DISABLED=1
  "DATABASE_URL=$DB_ASYNC" "DATABASE_URL_SYNC=$DB_SYNC"
  "ENCRYPTION_KEYS=$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
  "JWT_SECRET=$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')"
  E2E_SCRIPTED_MODEL_ENABLED=true E2E_SEED_USER_ENABLED=true E2E_TEST_HELPERS_ENABLED=true
  "E2E_FIXTURE_LOCALE=$FIXTURE_LOCALE"
  "E2E_USER_EMAIL=$USER_EMAIL" "E2E_USER_PASSWORD=$USER_PASSWORD" "E2E_USER_NAME=$USER_NAME"
  RATE_LIMIT_ENABLED=false
  CHECKPOINTER_POOL_MIN_SIZE=1 CHECKPOINTER_POOL_MAX_SIZE=4
  "SKILL_NODE_MODULES_DIR=$VERIFY_REPO/backend/skill-node/node_modules"
  "CORS_ALLOWED_ORIGINS=$APP_URL" "ACCOUNT_PUBLIC_ORIGIN=$APP_URL" COOKIE_SECURE=true
  "MOLDY_TEST_RUN_ROOT=$WORK" "PYTHONPATH=$VERIFY_REPO/backend"
)

if [[ "$PG_DB" == moldy_skill_evaluation ]]; then
  BACKEND_ENV+=(
    SKILL_SANDBOX_ENABLED=true SKILL_SANDBOX_USE_SERVER_PROXY=true
    "SKILL_INSPECTOR_IMAGE=$SKILL_INSPECTOR_IMAGE"
    "SKILL_SANDBOX_DOMAIN=$SKILL_SANDBOX_DOMAIN" "SKILL_SANDBOX_API_KEY=$SKILL_SANDBOX_API_KEY"
    GOAL_SANDBOX_WARM_POOL_ENABLED=false
  )
else
  BACKEND_ENV+=(SKILL_EVALUATION_ENABLED=false)
fi

if [[ "$PG_DB" == moldy_abcd_b ]]; then
  BACKEND_ENV+=(
    "DOCUMENT_ENGINE_IMAGE=${TEST_DOCUMENT_ENGINE_IMAGE:?}" "DOCUMENT_STUDIO_IMAGE=${TEST_STUDIO_IMAGE:?}"
    "DOCUMENT_HANGUL_IMAGE=${TEST_HANGUL_IMAGE:?}" "DOCUMENT_PRINT_IMAGE=${TEST_PRINT_IMAGE:?}"
    "DOCUMENT_DIAGRAM_IMAGE=${TEST_DIAGRAM_IMAGE:?}" "TEST_DIAGRAM_PACKAGE=${TEST_DIAGRAM_PACKAGE:?}"
  )
elif [[ -n "$SKILL_SANDBOX_IMAGE" ]]; then
  BACKEND_ENV+=("SKILL_SANDBOX_IMAGE=$SKILL_SANDBOX_IMAGE")
fi

echo "[2/4] alembic upgrade head"
(cd "$VERIFY_REPO/backend" && "${BACKEND_ENV[@]}" ./.venv/bin/alembic upgrade head) \
  >"$RUN_DIR/logs/migrate.log" 2>&1

echo "[3/4] backend and workers"
start_service() {
  local name="$1" dir="$2"
  shift 2
  set -m
  (cd "$dir" && exec "$@") >"$RUN_DIR/logs/$name.log" 2>&1 &
  local pid=$! started
  set +m
  state_set "$RUN_DIR" "${name}_PGID" "$pid"
  started="$(group_started "$pid")"
  state_set "$RUN_DIR" "${name}_STARTED" "$started"
}
start_service BACKEND "$WORK/backend" "${BACKEND_ENV[@]}" "${RUNNER[@]}" -m uvicorn \
  app.main:app --host 127.0.0.1 --port "$BACKEND_PORT"
wait_until 120 "backend /api/health" curl -fsS "http://127.0.0.1:$BACKEND_PORT/api/health"
if [[ "$PG_DB" == moldy_skill_evaluation ]]; then
  (cd "$WORK/backend" && "${BACKEND_ENV[@]}" "${RUNNER[@]}" seed) >"$RUN_DIR/logs/evaluation.log" 2>&1
fi
RUN_TYPES="$(cd "$WORK/backend" && "${BACKEND_ENV[@]}" "$PYTHON" -c 'from app.conversation_runs.site import RUN_JOBS; print(",".join(RUN_JOBS))')"
if [[ "$PG_DB" == moldy_abcd_b ]]; then
  declare -p BACKEND_ENV RUNNER RUN_TYPES >"$WORK/replay.env"
  declare -f start_service >>"$WORK/replay.env"
fi
start_service WORKER "$WORK/backend" "${BACKEND_ENV[@]}" "${RUNNER[@]}" -m app.jobs.worker
start_service RUN_WORKER "$WORK/backend" "${BACKEND_ENV[@]}" "${RUNNER[@]}" -m app.jobs.worker --types "$RUN_TYPES"
for name in WORKER RUN_WORKER; do
  wait_until 90 "$name" grep -Eq 'job worker .+ started' "$RUN_DIR/logs/$name.log"
done

echo "[4/4] frontend and Portless $APP_URL"
WEB_ENV=(env -i "PATH=$PATH" "HOME=$HOME" "TMPDIR=${TMPDIR:-/tmp}" "MOLDY_TEST_RUN_ROOT=$WORK"
  "E2E_BASE_URL=$APP_URL" "E2E_FRONTEND_PORT=$FRONTEND_PORT" "E2E_BACKEND_PORT=$BACKEND_PORT")
start_service PROXY "$WORK" "${WEB_ENV[@]}" node "$VERIFY_REPO/scripts/portless-test.mjs"
(cd "$WORK/frontend" && "${WEB_ENV[@]}" bun run prepare:assets) >"$RUN_DIR/logs/frontend-prepare.log" 2>&1
start_service FRONTEND "$WORK/frontend" "${WEB_ENV[@]}" NEXT_PUBLIC_API_BASE_URL=/ \
  NEXT_TELEMETRY_DISABLED=1 bun run next dev --webpack --hostname 127.0.0.1 --port "$FRONTEND_PORT"
wait_until 15 "Portless HTTPS" curl -fsS --max-time 5 --cacert "$WORK/tls/ca.crt" -o /dev/null "$APP_URL/api/health"
wait_until 300 "frontend /login" curl -fsS --max-time 90 --cacert "$WORK/tls/ca.crt" -o /dev/null "$APP_URL/login"

bash "$VERIFY_SKILL_DIR/scripts/doctor.sh" "$RUN_ID"
ln -sfn "runs/$RUN_ID" "$VERIFY_ROOT/current"
echo "RUN_ID=$RUN_ID"
echo "APP_URL=$APP_URL  API_URL=$APP_URL"
echo "evidence: $RUN_DIR/evidence"
