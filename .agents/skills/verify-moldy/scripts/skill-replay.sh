#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
RUN_DIR="$(resolve_run_dir "$1")"
load_state "$RUN_DIR"
[[ "$PG_DB" == moldy_abcd_b && ! -f "$RUN_DIR/CLEANED" ]]
source "$WORK/replay.env"
cd "$WORK/backend"
case "$2" in
 lookup)
   source "$WORK/switch.env"
   "${BACKEND_ENV[@]}" "${RUNNER[@]}" -m app.services.skill_receipts "$3" "$4" "$5" ;;
 seed) "${BACKEND_ENV[@]}" "${RUNNER[@]}" seed "$3" ;;
 restart|legacy|compare|docs|images|manual)
   services=(WORKER RUN_WORKER)
   if [[ "$2" != restart ]]; then
     services+=(BACKEND)
     case "$2" in
       compare) mode=compare; docs=true; images=false ;;
       legacy) mode=legacy; docs=false; images=false ;;
       docs) mode=enforce; docs=true; images=false ;;
       images) mode=enforce; docs=true; images=true ;;
       manual) mode=enforce; docs=false; images=false ;;
     esac
     BACKEND_ENV+=("SKILL_POLICY_MODE=$mode" "SKILL_INTERNAL_AUTO=$docs" "SKILL_IMAGE_CONSENT=$images")
     declare -p BACKEND_ENV >"$WORK/switch.env"
   elif [[ -f "$WORK/switch.env" ]]; then
     source "$WORK/switch.env"
   fi
   for key in "${services[@]}"; do
     group="${key}_PGID"
     since="${key}_STARTED"
     owned_group "${!group}" "${!since}"
     kill -TERM -- "-${!group}"
     for i in {1..60}; do
       if ! kill -0 -- "-${!group}" 2>/dev/null; then break; fi
       sleep 1
     done
     if kill -0 -- "-${!group}" 2>/dev/null; then exit 1; fi
     mv "$RUN_DIR/logs/$key.log" "$RUN_DIR/logs/$key.${!group}.log"
   done
   if [[ "$2" != restart ]]; then
     start_service BACKEND "$WORK/backend" "${BACKEND_ENV[@]}" "${RUNNER[@]}" -m uvicorn app.main:app --host 127.0.0.1 --port "$BACKEND_PORT"
     wait_until 120 "backend /api/health" curl -fsS "http://127.0.0.1:$BACKEND_PORT/api/health"
   fi
   start_service WORKER "$WORK/backend" "${BACKEND_ENV[@]}" "${RUNNER[@]}" -m app.jobs.worker
   start_service RUN_WORKER "$WORK/backend" "${BACKEND_ENV[@]}" "${RUNNER[@]}" -m app.jobs.worker --types "$RUN_TYPES"
   for key in WORKER RUN_WORKER; do
     wait_until 90 "$key" grep -Eq 'job worker .+ started' "$RUN_DIR/logs/$key.log"
   done ;;
 *) exit 64 ;;
esac
