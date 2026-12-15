"""Pin the slide photo and data label changes used in the offline GenOffice 0.14.625 guest."""

import hashlib
import json
import struct
from pathlib import Path

SHA = "4fe0a1a6d589edaaba2f80f2459dd401cae4cf2e3650951e2303026f8c833972"
APP_SHA = "f0d5f25390139a83c6beaa14de330b1ee6483179a6947bd21f0310803229c4f7"
CALL = "(target) => exportPdf(ctxRef.current, target)"
SNAPSHOT = """/* Moldy change: await decoded slide photos instead of a pending React update. */
        async (target) => {
          const state = ctxRef.current;
          const images = await loadImages(state.slides, state.images);
          for (const url of collectSlideImageUrls(state.slides)) {
            if (!images.has(url)) throw new Error("Missing slide image");
          }
          return exportPdf({ ...state, images }, target);
        }"""


def apply(path: Path):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA or raw.count(CALL.encode()) != 1:
        raise ValueError("Recheck GenOffice image loading before upgrading the print guest")
    path.write_bytes(raw.replace(CALL.encode(), SNAPSHOT.encode()))


def _integrity(source: bytes, block_size: int) -> dict:
    return {
        "algorithm": "SHA256",
        "hash": hashlib.sha256(source).hexdigest(),
        "blockSize": block_size,
        "blocks": [
            hashlib.sha256(source[start : start + block_size]).hexdigest()
            for start in range(0, len(source), block_size)
        ],
    }


def apply_chart_labels(path: Path, expected_sha: str = APP_SHA) -> None:
    """Update the bundled PDF chart path without moving any file in the pinned ASAR."""
    raw = path.read_bytes()
    error = "Recheck GenOffice horizontal bar labels before upgrading the print guest"
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError(error)
    _, header_size, _, json_size = struct.unpack_from("<4I", raw)
    header = json.loads(raw[16 : 16 + json_size])
    entry = header["files"]["out"]["files"]["main"]["files"]["index.js"]
    start = 8 + header_size + int(entry["offset"])
    end = start + entry["size"]
    script = raw[start:end]
    rule = b'      fontSizePx: size2,\n      color: inside ? "#FFFFFF" : ov?.color ?? "#404040",\n      ...'
    fixed = b'fontSizePx:size2,\ncolor:inside?"#FFFFFF":ov?.color??model.defaultTextColor??"#404040",\n  ...'
    integrity = entry["integrity"]
    size = integrity["blockSize"]
    if script.count(rule) != 1 or len(rule) != len(fixed) or integrity != _integrity(script, size):
        raise ValueError(error)
    updated = script.replace(rule, fixed)
    revised = _integrity(updated, size)
    meta = raw[: 8 + header_size]
    original = [integrity["hash"], *integrity["blocks"]]
    changed = [revised["hash"], *revised["blocks"]]
    for old, new in zip(original, changed, strict=True):
        if old == new:
            continue
        if meta.count(old.encode()) != 1:
            raise ValueError(error)
        meta = meta.replace(old.encode(), new.encode())
    path.write_bytes(meta + raw[len(meta) : start] + updated + raw[end:])


if __name__ == "__main__":
    resources = Path("/guest/opt/GenOffice/resources")
    apply(resources / "modules/slides/renderer/assets/index-JY7E49r0.js")
    apply_chart_labels(resources / "app.asar")
