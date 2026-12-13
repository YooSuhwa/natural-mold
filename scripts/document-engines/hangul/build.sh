#!/usr/bin/env bash
set -euo pipefail
: "${HWPX_STUDIO_DIR:?Set HWPX_STUDIO_DIR}"
: "${BASE:?Set BASE}"
: "${IMAGE_TAG:?Set IMAGE_TAG}"
here="$(cd "$(dirname "$0")" && pwd)"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/studio"
git -C "$HWPX_STUDIO_DIR" archive 58ba1202acf1a0f3a7a83d95ada46c1b589ede05 tools template presets engine assets LICENSE VERSION | tar -xf - -C "$stage/studio"
cp -RL "$here/../../../frontend/node_modules/@rhwp/core" "$stage/rhwp"
grep -q '"version": "0.7.15"' "$stage/rhwp/package.json"
mkdir "$stage/import"
archive="${RHWP_IMPORT_TGZ:-$stage/rhwp-core-0.9.2.tgz}"
if [[ -z "${RHWP_IMPORT_TGZ:-}" ]]; then
    npm pack --ignore-scripts --pack-destination "$stage" @rhwp/core@0.9.2
fi
[[ "$(shasum -a 256 < "$archive" | cut -d' ' -f1)" == 607faece75f24926e4264573a1507969e49991759a8a644801cdf211e221712b ]]
tar -xzf "$archive" --strip-components=1 -C "$stage/import"
cp "$here"/{worker.py,pdf_fields.py,Dockerfile,reopen.mjs,import-word.mjs} "$stage/"
uv pip install --python-platform "${PYTHON_PLATFORM:-x86_64-unknown-linux-gnu}" --python-version 3.12 --only-binary :all: --target "$stage/deps" -r "$here/requirements.txt"
docker build --network=none --build-arg BASE="$BASE" --tag "$IMAGE_TAG" "$stage"
docker image inspect "$IMAGE_TAG" --format '{{.Id}}'
