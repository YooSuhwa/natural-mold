from __future__ import annotations

import struct
import zlib
from io import BytesIO
from typing import Any

from httpx import AsyncClient, Response
from PIL import Image


def png_bytes(
    size: tuple[int, int] = (512, 512),
    color: tuple[int, ...] | int = (244, 237, 227),
    mode: str = "RGB",
    **save: Any,
) -> bytes:
    image = Image.new(mode, size, color)
    if mode == "RGB":
        image.putpixel((10, 10), (20, 120, 90))
    output = BytesIO()
    image.save(output, format="PNG", **save)
    return output.getvalue()


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def deep_rgb_png(size: int = 512) -> bytes:
    header = struct.pack(">IIBBBBB", size, size, 16, 2, 0, 0, 0)
    row = b"\0" + b"\x12\x34" * 3 * size
    pixels = zlib.compress(row * size)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", pixels)
        + _chunk(b"IEND", b"")
    )


def image_fields(
    appearance_version: int,
    *,
    capture_version: int = 1,
    replace_generated: bool | None = None,
    source_room_id: str | None = None,
) -> dict[str, str]:
    fields = {
        "appearance_version": str(appearance_version),
        "capture_version": str(capture_version),
    }
    if replace_generated is not None:
        fields["replace_generated"] = "true" if replace_generated else "false"
    if source_room_id is not None:
        fields["source_room_id"] = source_room_id
    return fields


async def upload_image(
    client: AsyncClient,
    agent_id: object,
    etag: str | None,
    appearance_version: int,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    **fields: Any,
) -> Response:
    sent = dict(headers or {})
    if etag is not None:
        sent["If-Match"] = etag
    return await client.put(
        f"/api/agents/{agent_id}/image",
        data=image_fields(appearance_version, **fields),
        files={"file": ("avatar.png", body if body is not None else png_bytes(), "image/png")},
        headers=sent,
    )


def builder_fields(
    card_id: str, proposal_revision: int, appearance: str, capture_version: int = 1
) -> dict[str, str]:
    return {
        "card_id": card_id,
        "proposal_revision": str(proposal_revision),
        "appearance": appearance,
        "capture_version": str(capture_version),
    }
