#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "$here/.build.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
cp "$here"/Dockerfile "$work/"
cp "$here"/SHA256SUMS.amd64 "$work/SHA256SUMS"
awk '{split($2, a, "-"); print a[1] "==" a[2] " --hash=sha256:" $1}' "$work/SHA256SUMS" > "$work/requirements.txt"
uv run --no-project --python 3.12 --with pip python -m pip download \
  --require-hashes --no-deps --only-binary=:all: -r "$work/requirements.txt" -d "$work"
docker build --network=none --iidfile "$work/id" "$work"
mv "$work/id" "$here/local-image.id"

repo=$(cd "$here/../.." && pwd)
export SCAN_IMAGE SCAN_SECONDS=780
SCAN_IMAGE=$(cat "$here/local-image.id")
cd "$repo"
(
  while true; do
    rm -rf frontend/.next
    bun run --cwd frontend build > "$RUNNER_TEMP/build.log" 2>&1 || tail -5 "$RUNNER_TEMP/build.log"
    echo "BUILD done at $(date -u +%T)"
  done
) &
builds=$!
cd backend
for loop in uvloop uvloop asyncio; do
  SCAN_LOOP=$loop PYTHONPATH=. .venv/bin/python -m pytest -q -s -p no:cacheprovider \
    tests/test_scan_many.py > "$RUNNER_TEMP/scan-$loop-$RANDOM.log" 2>&1 &
  scans+=($!)
done
wait "${scans[@]}" || true
kill "$builds" || true
grep -hE "HELD|JOURNAL|DONE|^   |Error|docker" "$RUNNER_TEMP"/scan-*.log | cut -c1-6000 || true
free -m
uptime
exit 1
