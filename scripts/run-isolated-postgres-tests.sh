#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: run-isolated-postgres-tests.sh paths <file|test-id>... [--manifest <evidence-json>]" >&2
  echo "   or: run-isolated-postgres-tests.sh <all|shard-1|shard-2|shard-3|shard-4|migration-roundtrip|self-test|stream-resume|queue-concurrency|agent-lifecycle|company-administration> --manifest <evidence-json>" >&2
  echo "   or: run-isolated-postgres-tests.sh run-lifecycle stream-resume --manifest <evidence-json>" >&2
  exit 64
}

if [[ $# -ge 2 && "$1" == "paths" && "$2" != "--manifest" ]]; then
  arguments=("$@")
elif [[ $# -eq 4 && "$1" == "run-lifecycle" && "$2" == "stream-resume" && "$3" == "--manifest" ]]; then
  arguments=("run-lifecycle+stream-resume" --manifest "$4")
elif [[ $# -eq 3 && "$2" == "--manifest" ]]; then
  case "$1" in
    all|shard-1|shard-2|shard-3|shard-4|migration-roundtrip|self-test|stream-resume|queue-concurrency|agent-lifecycle|company-administration) arguments=("$@") ;;
    *) usage ;;
  esac
else
  usage
fi

repo_root="$(cd "$(/usr/bin/dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
exec "$repo_root/backend/.venv/bin/python" "$repo_root/scripts/postgres_test_runner.py" \
  "${arguments[@]}"
