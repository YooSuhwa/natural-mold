#!/usr/bin/env bash
# Build only from the local, checksum-pinned Linux arm64 wheel set.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
wheels=${1:?사용법: bash docker/skill-inspector/install.sh <wheel 디렉터리>}
tmp=$(mktemp -d "$here/.build.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
docker image inspect python:3.12-slim >/dev/null
cp "$here"/{Dockerfile,SHA256SUMS} "$tmp/"
while read -r expected filename; do
  if [[ ! "$filename" =~ ^[a-zA-Z0-9_.+-]+\.whl$ || ! -f "$wheels/$filename" ]]; then
    echo "필요한 검사기 파일을 찾지 못했습니다. $filename" >&2
    exit 1
  fi
  cp "$wheels/$filename" "$tmp/"
done < "$here/SHA256SUMS"
docker build --network=none --pull=false --iidfile "$tmp/id" "$tmp"
image=$(cat "$tmp/id")
[[ "$image" =~ ^sha256:[a-f0-9]{64}$ ]]
docker image inspect "$image" >/dev/null
mv "$tmp/id" "$here/local-image.id"
echo "검사기 설치 완료. API와 워커를 다시 시작해 주세요."
