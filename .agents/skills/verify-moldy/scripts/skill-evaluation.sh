#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

for name in SKILL_EVALUATION_ENABLED SKILL_AGENT_EVALUATION_ENABLED SKILL_SANDBOX_ENABLED; do
  case "${!name-true}" in
    true|True|TRUE|1) ;;
    *) echo "$name is disabled. The evaluation journey cannot start." >&2; exit 1 ;;
  esac
done
if [[ "${1:-}" != --run ]]; then
  if [[ $# -gt 1 || ( $# == 1 && ! "$1" =~ ^skill-evaluation(-edit)?$ ) ]]; then
    echo 'Usage: skill-evaluation.sh [skill-evaluation|skill-evaluation-edit]' >&2
    exit 64
  fi
  exec bash "$VERIFY_REPO/scripts/with-test-sandbox.sh" bash "$VERIFY_SKILL_DIR/scripts/skill-evaluation.sh" --run "$@"
fi
shift
if [[ $# == 0 ]]; then
  set -- skill-evaluation skill-evaluation-edit
elif [[ $# != 1 || ! "$1" =~ ^skill-evaluation(-edit)?$ ]]; then
  exit 64
fi
scripts="$VERIFY_SKILL_DIR/scripts"
result="$(VERIFY_SKILL_EVALUATION=1 bash "$scripts/up.sh")"
printf '%s\n' "$result"
id="$(printf '%s\n' "$result" | sed -n 's/^RUN_ID=//p')"
validate_run_id "$id"
trap 'bash "$scripts/down.sh" "$id"' EXIT
bash "$scripts/doctor.sh" "$id"
status=0
for journey in "$@"; do
  node "$scripts/drive.mjs" "$journey" --run "$id" || status=1
done
exit "$status"
