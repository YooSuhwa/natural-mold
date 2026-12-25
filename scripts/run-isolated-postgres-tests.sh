#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: run-isolated-postgres-tests.sh paths <file|test-id>... [--manifest <evidence-json>]" >&2
  echo "   or: run-isolated-postgres-tests.sh <all|shard-N|migration-roundtrip|self-test> --manifest <evidence-json>" >&2
  exit 64
}

if [[ $# -ge 2 && "$1" == "paths" && "$2" != "--manifest" ]]; then
  arguments=("$@")
elif [[ $# -eq 3 && "$2" == "--manifest" ]]; then
  case "$1" in
    all|shard-*|migration-roundtrip|self-test) arguments=("$@") ;;
    *) usage ;;
  esac
else
  usage
fi

repo_root="$(cd "$(/usr/bin/dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
exec "$repo_root/backend/.venv/bin/python" "$repo_root/scripts/postgres_test_runner.py" \
  "${arguments[@]}"
