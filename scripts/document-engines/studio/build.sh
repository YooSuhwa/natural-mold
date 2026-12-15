#!/usr/bin/env bash
set -euo pipefail
: "${HWPX_STUDIO_DIR:?Set HWPX_STUDIO_DIR}"
: "${BASE:?Set BASE to the pinned Moldy Hangul image}"
: "${IMAGE_TAG:?Set IMAGE_TAG}"
: "${PLATFORM:?Set PLATFORM to the target uv Python platform}"
here="$(cd "$(dirname "$0")" && pwd)"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/hangeul"
git -C "$HWPX_STUDIO_DIR" archive 58ba1202acf1a0f3a7a83d95ada46c1b589ede05 | tar -xf - -C "$stage/hangeul"
fetch_source() {
  local repo="$1" revision="$2"
  curl -fsSL "https://codeload.github.com/$repo/tar.gz/$revision" | tar -xzf - -C "$stage"
}
fetch_source wjgoarxiv/proxlsx-skill 5f659d8e27e0242577882064ab6469df7beea829
fetch_source byungjunjang/slide-master d3d1240957b1f8c30788bad174d0726283c165f7
uv pip install --target "$stage/site" --no-build --no-deps --python-platform "$PLATFORM" --python-version 3.12 -r "$here/requirements.txt"
cp "$here"/{Dockerfile,author.py,geometry.mjs,layout.mjs} "$stage/"
docker build --network=none --build-arg "BASE=$BASE" -t "$IMAGE_TAG" "$stage"
docker image inspect --format '{{.Id}}' "$IMAGE_TAG"
