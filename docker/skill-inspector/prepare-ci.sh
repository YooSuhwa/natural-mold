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
