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
fonts="${NANUM_DEB:-$stage/fonts.deb}"
if [[ -z "${NANUM_DEB:-}" ]]; then
    curl -fsSL --max-time 90 https://deb.debian.org/debian/pool/main/f/fonts-nanum/fonts-nanum_20200506-1_all.deb -o "$fonts"
fi
[[ "$(shasum -a 256 < "$fonts" | cut -d' ' -f1)" == 5e86c346e6485b694e1f0ebd27132892fcf014d1b975de4fd21d1654ddf37043 ]]
mkdir "$stage/fonts"
symbols="${DEJAVU_DEB:-$stage/symbols.deb}"
if [[ -z "${DEJAVU_DEB:-}" ]]; then
    curl -fsSL --max-time 90 https://deb.debian.org/debian/pool/main/f/fonts-dejavu/fonts-dejavu-core_2.37-8_all.deb -o "$symbols"
fi
[[ "$(shasum -a 256 < "$symbols" | cut -d' ' -f1)" == 86635b3d25b3655fc11cb3ecc3af59f0bf19643b02b94f2de48bd10253cdba12 ]]
ar -p "$symbols" data.tar.xz | tar -xJf - -C "$stage" \
    ./usr/share/fonts/truetype/dejavu/DejaVuSans.ttf ./usr/share/doc/fonts-dejavu-core/copyright
cp "$stage/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf" "$stage/fonts/"
cp "$stage/usr/share/doc/fonts-dejavu-core/copyright" "$stage/fonts/dejavu-copyright"
nanum=./usr/share/fonts/truetype/nanum
ar -p "$fonts" data.tar.xz | tar -xJf - -C "$stage" \
    "$nanum/NanumMyeongjo.ttf" "$nanum/NanumGothic.ttf" "$nanum/NanumGothicBold.ttf" \
    ./usr/share/doc/fonts-nanum/copyright
cp "$stage/$nanum/"*.ttf "$stage/usr/share/doc/fonts-nanum/copyright" "$stage/fonts/"
cp "$here"/{worker.py,pdf_fields.py,Dockerfile,image-evidence.mjs,verify-positions.mjs,reopen.mjs,import-word.mjs,export-pdf.mjs,hangul_pdf.py,hangul_figures.py,printed_pages.py} "$stage/"
uv pip install --python-platform "${PYTHON_PLATFORM:-x86_64-unknown-linux-gnu}" --python-version 3.12 --only-binary :all: --target "$stage/deps" -r "$here/requirements.txt"
docker build --network=none --build-arg BASE="$BASE" --tag "$IMAGE_TAG" "$stage"
docker image inspect "$IMAGE_TAG" --format '{{.Id}}'
