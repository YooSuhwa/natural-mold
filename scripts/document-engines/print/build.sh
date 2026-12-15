#!/usr/bin/env bash
set -euo pipefail
: "${GENOFFICE_DEB:?Supply the verified GenOffice 0.14.625 amd64 package}"
: "${IMAGE_TAG:?Use a fresh local image tag}"
here="$(cd "$(dirname "$0")" && pwd)"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp "$GENOFFICE_DEB" "$stage/go.deb"
cp "$here"/{Dockerfile,init,prepare.sh,slide_export.py,boot,job.py,worker.py} "$stage/"
docker build --progress=plain --tag "$IMAGE_TAG" "$stage"
docker image inspect "$IMAGE_TAG" --format '{{.Id}}'
