#!/usr/bin/env bash
set -euo pipefail
: "${PLATFORM:?Set PLATFORM to the target uv Python platform}"
here="$(cd "$(dirname "$0")" && pwd)"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
uv pip install --target "$stage/site" --python-version 3.12 --python-platform "$PLATFORM" \
  --only-binary :all: playwright==1.60.0 greenlet==3.5.6 pyee==13.0.1 typing-extensions==4.16.0
cp "$here"/{Dockerfile,export.py} "$stage/"
tag="${IMAGE_TAG:-moldy-diagram:local}"
docker build --network=none -t "$tag" "$stage"
docker image inspect --format '{{.Id}}' "$tag"
