"""Pin the slide image snapshot used in the offline GenOffice 0.14.625 guest."""

import hashlib
from pathlib import Path

SHA = "4fe0a1a6d589edaaba2f80f2459dd401cae4cf2e3650951e2303026f8c833972"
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


if __name__ == "__main__":
    apply(Path("/guest/opt/GenOffice/resources/modules/slides/renderer/assets/index-JY7E49r0.js"))
