#!/usr/bin/env bash
# Stop this run's process groups and Postgres cluster, keeping logs and evidence.
# Usage: down.sh [run-id]   (default: .verify-moldy/current). Idempotent.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

RUN_DIR="$(resolve_run_dir "$@")" || exit 2
load_state "$RUN_DIR" || exit 2

[[ -f "$RUN_DIR/CLEANED" ]] && exit 0

stop_group() {
  local name="$1" pid_key="${1}_PGID" start_key="${1}_STARTED" signal
  local pgid="${!pid_key:-}" started="${!start_key:-}"
  [[ -n "$pgid" ]] || return 0
  [[ "$pgid" =~ ^[1-9][0-9]*$ && "$pgid" != 1 ]] || return 1
  for signal in TERM KILL; do
    kill -0 -- "-$pgid" 2>/dev/null || return 0
    if ! owned_group "$pgid" "$started"; then
      echo "verify-moldy: cannot verify $name group $pgid; scratch data retained" >&2
      return 1
    fi
    kill "-$signal" -- "-$pgid" 2>/dev/null
    for _ in $(seq 1 15); do
      if ! kill -0 -- "-$pgid" 2>/dev/null; then
        echo "stopped $name (pgid $pgid)"
        return 0
      fi
      sleep 1
    done
  done
  echo "verify-moldy: $name group $pgid is still alive; scratch data retained" >&2
  return 1
}

failed=0
for service in PROXY FRONTEND RUN_WORKER WORKER BACKEND; do
  stop_group "$service" || failed=1
done
((failed == 0)) || exit 1
if [[ -n "${PG_DATA:-}" && -f "$PG_DATA/postmaster.pid" ]]; then
  if ! "$PG_BIN/pg_ctl" -D "$PG_DATA" -m fast -w stop; then
    echo "verify-moldy: postgres stop failed; scratch data retained" >&2
    exit 1
  fi
  echo "stopped postgres $PG_DATA"
fi
rm -rf "$RUN_DIR/data" "$RUN_DIR/pg" "$RUN_DIR/.moldy-test-run.verify" || exit 1
rm -f "$RUN_DIR/.pwfile" || exit 1
date -u +%FT%TZ >"$RUN_DIR/CLEANED" || exit 1
echo "cleaned run $RUN_ID; evidence kept at $RUN_DIR/evidence, logs at $RUN_DIR/logs"
