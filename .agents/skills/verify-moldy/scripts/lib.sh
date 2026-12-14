#!/usr/bin/env bash
# Shared helpers for verify-moldy scripts. Source, do not execute.

VERIFY_SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
VERIFY_REPO="$(git -C "$VERIFY_SKILL_DIR" rev-parse --show-toplevel)"
VERIFY_ROOT="$VERIFY_REPO/.verify-moldy"

# resolve_run_dir [run-id] -> prints the run directory (default: .verify-moldy/current)
resolve_run_dir() {
  local id="${1-${VERIFY_RUN_ID:-}}"
  if (( $# > 1 )); then
    echo "Expected at most one run ID" >&2
    return 1
  fi
  if (( $# )) || [[ -n "$id" ]]; then
    validate_run_id "$id" || return 1
    echo "$VERIFY_ROOT/runs/$id"
  elif [[ -L "$VERIFY_ROOT/current" ]]; then
    (cd "$VERIFY_ROOT/current" && pwd -P)
  else
    echo "verify-moldy: no run id given and no .verify-moldy/current link" >&2
    return 1
  fi
}

# load_state <run-dir> -> sources state.env into the current shell
load_state() {
  local state="$1/state.env"
  if [[ ! -f "$state" || -L "$state" || -L "$1" || "${1%/*}" != "$VERIFY_ROOT/runs" ]]; then
    echo "verify-moldy: missing $state" >&2
    return 1
  fi
  # Partial launches may not have recorded any process yet.
  unset RUN_ID RUN_DIR WORK PG_BIN PG_DATA PG_PORT
  unset PROXY_PGID FRONTEND_PGID RUN_WORKER_PGID WORKER_PGID BACKEND_PGID
  unset PROXY_STARTED FRONTEND_STARTED RUN_WORKER_STARTED WORKER_STARTED BACKEND_STARTED
  # shellcheck disable=SC1090
  source "$state" || return 1
  [[ "${RUN_DIR:-}" == "$1" && "${RUN_ID:-}" == "${1##*/}" ]] || return 1
  [[ -z "${WORK:-}" || "$WORK" == "$1/.moldy-test-run.verify" ]] || return 1
  [[ -z "${PG_DATA:-}" || "$PG_DATA" == "$1/pg" ]] || return 1
}

# state_set <run-dir> KEY VALUE -> appends/overrides a key in state.env
state_set() {
  local state="$1/state.env"
  printf '%s=%q\n' "$2" "$3" >>"$state"
}

validate_run_id() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || { echo "Invalid run ID" >&2; return 1; }
}

# wait_until <timeout-seconds> <description> <command...>
wait_until() {
  local timeout="$1" what="$2"
  shift 2
  local start=$SECONDS
  until "$@" >/dev/null 2>&1; do
    if ((SECONDS - start >= timeout)); then
      echo "verify-moldy: timed out after ${timeout}s waiting for $what" >&2
      return 1
    fi
    sleep 2
  done
}

group_started() {
  local pid="$1" group started
  [[ "$pid" =~ ^[1-9][0-9]*$ && "$pid" != 1 ]] || return 1
  read -r group started < <(LC_ALL=C TZ=UTC ps -p "$pid" -o pgid=,lstart=) || return 1
  [[ "$group" == "$pid" && -n "$started" ]] || return 1
  printf '%s\n' "$started"
}

owned_group() {
  local pid="$1" started="$2" cwd
  [[ -n "${WORK:-}" && -n "$started" && "$(group_started "$pid")" == "$started" ]] || return 1
  cwd="$(lsof -nP -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')" || return 1
  [[ "$cwd" == "$WORK" || "$cwd" == "$WORK/backend" || "$cwd" == "$WORK/frontend" ]]
}
