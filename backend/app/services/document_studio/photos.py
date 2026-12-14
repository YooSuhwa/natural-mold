"""Accept an existing, bounded photograph from the current conversation."""

import io
from typing import Literal

from PIL import Image, ImageOps


def prepare(data: bytes, target: Literal["report", "cover", "detail"]) -> bytes:
    if not 0 < len(data) <= 10 * 1024**2:
        raise ValueError("Invalid image size")
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as source:
            if (
                not 16 <= source.width <= 8192
                or not 16 <= source.height <= 8192
                or source.width * source.height > 12_000_000
                or getattr(source, "is_animated", False)
            ):
                raise ValueError("Unsupported image dimensions")
            pixels = ImageOps.exif_transpose(source).convert("RGBA")
            matte = Image.new("RGB", pixels.size, "white")
            matte.paste(pixels, mask=pixels.getchannel("A"))
            output = io.BytesIO()
            if target == "report":
                photo = ImageOps.fit(matte, (1380, 920), Image.Resampling.LANCZOS)
                photo.save(output, "JPEG", quality=90, optimize=True)
            else:
                size = (1064, 1200) if target == "cover" else (1360, 960)
                photo = ImageOps.fit(matte, size, Image.Resampling.LANCZOS)
                photo.save(output, "JPEG", quality=92, optimize=True)
            return output.getvalue()
    except (Image.DecompressionBombError, SyntaxError, OSError, RuntimeError) as e:
        raise ValueError("Cannot read the selected image") from e
