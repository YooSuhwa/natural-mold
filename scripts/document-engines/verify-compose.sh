#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} != --isolated ]]; then
  [[ $# == 2 ]] || { echo "Usage: bash verify-compose.sh BUNDLE SHA256" >&2; exit 64; }
  exec env -i PATH="$PATH" HOME="$HOME" USER="${USER:-moldy}" TMPDIR="${TMPDIR:-/tmp}" \
    PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-}" bash "$0" --isolated "$@"
fi
umask 077
repo=$(cd "$(dirname "$0")/../.." && pwd -P)
kit=$(cd "$2" && pwd -P)
test -x "$repo/frontend/node_modules/.bin/playwright"
work=$(mktemp -d "${TMPDIR:-/tmp}/moldy-documents.XXXXXXXX")
export DOC_VERIFY_ROOT="$repo" DOC_VERIFY_WORK="$work"
VERIFY_NAME="moldy-doc-$(python3 -c 'import secrets;print(secrets.token_hex(8))')"
export VERIFY_NAME
mkdir "$work/src" "$work/frontend"
cd "$work/src"
activated=0
stack() {
  python3 scripts/document-engines/deploy.py compose -p "$VERIFY_NAME" -f scripts/document-engines/test-compose.yml "$@"
}
cleanup() {
  local rc=$?
  trap - EXIT
  if [[ $activated == 1 ]]; then
    stack down -v --timeout 15 || rc=1
    remaining=$(docker container ls -aq --filter "label=com.docker.compose.project=$VERIFY_NAME") || rc=1
    [[ -z $remaining ]] || rc=1
    for resource in volume network; do
      remaining=$(docker "$resource" ls -q --filter "label=com.docker.compose.project=$VERIFY_NAME") || rc=1
      [[ -z $remaining ]] || rc=1
    done
    for tag in app web reader pg; do
      if docker image inspect "$VERIFY_NAME:$tag" >/dev/null 2>&1; then
        docker image rm "$VERIFY_NAME:$tag" >/dev/null || rc=1
      fi
    done
  fi
  cd "$repo"
  rm -rf "$work"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
git -C "$repo" archive HEAD | (umask 022; tar xf -)
python3 scripts/document-engines/deploy.py install "$kit" --sha256 "$3"
if [[ -d "$repo/backend/document-worker/ocr-models/ppocr" ]]; then
  cp -R "$repo/backend/document-worker/ocr-models/ppocr" backend/document-worker/ocr-models/
  chmod -R a+rX backend/document-worker/ocr-models/ppocr
fi
read -r E2E_FRONTEND_PORT E2E_BACKEND_PORT < <(python3 - <<'PY'
import socket
with socket.socket() as web, socket.socket() as api:
    web.bind(("127.0.0.1", 0))
    api.bind(("127.0.0.1", 0))
    print(web.getsockname()[1], api.getsockname()[1])
PY
)
export E2E_FRONTEND_PORT E2E_BACKEND_PORT MOLDY_FRONTEND_PORT="$E2E_FRONTEND_PORT"
export E2E_BASE_URL="http://127.0.0.1:$E2E_FRONTEND_PORT" E2E_API_BASE_URL="http://127.0.0.1:$E2E_BACKEND_PORT"
export NEXT_PUBLIC_API_BASE_URL="$E2E_API_BASE_URL" E2E_USER_EMAIL=seoyun.kim@example.com
E2E_USER_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export E2E_USER_PASSWORD E2E_PROJECT=scripted-full E2E_LANE=scripted E2E_AUTH_STATE_PATH="$work/auth.json"
export VERIFY_PG="$VERIFY_NAME:pg"
if docker image inspect moldy-postgres:local >/dev/null 2>&1; then
  VERIFY_PG=$(docker image inspect moldy-postgres:local --format '{{.Id}}')
fi
activated=1
if [[ $VERIFY_PG == "$VERIFY_NAME:pg" ]]; then stack build postgres; fi
stack build backend document-reader frontend
stack up -d --no-build --wait --wait-timeout 150 postgres document-reader document-office document-hangul document-print
stack run --rm migrate
stack up -d --no-deps --no-build --wait --wait-timeout 180 backend worker run-worker frontend
mkdir -p "$work/frontend/public"
stack cp frontend:/app/frontend/public/document-engines "$work/frontend/public/"
(
  cd "$work/frontend"
  node "$repo/frontend/node_modules/@playwright/test/cli.js" test \
    --config "$repo/scripts/document-engines/browser.config.mjs" --project=scripted-full
)
python3 - "$work/report.json" <<'PY'
import hashlib,json,sys
from pathlib import Path
sys.path.insert(0,"scripts/document-engines")
import review
raw=Path(sys.argv[1]).read_bytes()
report=json.loads(raw)
stats=report["stats"]
specs=[spec for file in report["suites"] for suite in file["suites"] for spec in suite["specs"]]
for prefix in review.CASES:
    matches=[s for s in specs if s["title"].startswith(prefix) and s["ok"]]
    if len(matches)!=1:
        sys.exit(f"Missing check: {prefix}")
if stats["expected"]!=len(review.CASES) or any(stats[k] for k in ("skipped","unexpected","flaky")):
    sys.exit("Incomplete document checks")
if not all(report["config"]["metadata"][key] is True for key in review.REQUIRED):
    sys.exit("Incomplete document features")
print("Document checks", stats, hashlib.sha256(raw).hexdigest())
PY
