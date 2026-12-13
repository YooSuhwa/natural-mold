from __future__ import annotations

import asyncio
import hashlib
from html.parser import HTMLParser
from pathlib import Path

from fastapi import HTTPException

from app.config import settings
from app.error_codes import file_not_found
from app.services.document_jobs import document_mime, parse_document


class _TableText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"tr", "br", "table"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"}:
            self.parts.append("\t")
        elif tag == "table":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain_text(markdown: str) -> bytes:
    parser = _TableText()
    parser.feed(markdown)
    parser.close()
    lines = "".join(parser.parts).splitlines()
    return "\n".join(line.strip() for line in lines if line.strip()).encode()


async def hangul_preview(
    path: Path, name: str, mime: str, digest: str | None
) -> tuple[bytes, bool]:
    def read() -> bytes:
        with path.open("rb") as source:
            data = source.read(settings.upload_max_bytes + 1)
        if len(data) > settings.upload_max_bytes or hashlib.sha256(data).hexdigest() != digest:
            raise file_not_found()
        document_mime(name, mime, data)
        return data

    try:
        data = await asyncio.to_thread(read)
    except (ValueError, OSError) as exc:
        raise file_not_found() from exc
    try:
        markdown, warnings = await parse_document(data, Path(name).suffix.lower())
        text = await asyncio.to_thread(_plain_text, markdown)
    except (ValueError, OSError, TimeoutError) as exc:
        raise HTTPException(503, "Document preview unavailable") from exc
    return text, bool(warnings) or len(markdown) >= 2_000_000
