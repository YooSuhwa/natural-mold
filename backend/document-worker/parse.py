import asyncio
import base64
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import unescape

from kordoc import AsyncKordocClient, KordocConfig


def raster_pages(data: bytes) -> set[int]:
    report = subprocess.run(  # noqa: S603
        ["pdfimages", "-list", "-"],  # noqa: S607
        input=data,
        capture_output=True,
        timeout=10,
        check=True,
    )
    return {
        int(fields[0])
        for row in report.stdout.splitlines()
        if (fields := row.split()) and fields[0].isdigit()
    }


async def pdf_content(client: AsyncKordocClient, data: bytes, pages: list[int]) -> str:
    if len(pages) > 8 or any(page < 1 or page > 100000 for page in pages):
        raise ValueError("Invalid page selection")
    options = {"pages": ",".join(map(str, pages))} if pages else {}
    result = await client.parse_bytes(data, suffix=".pdf", images=False, ocr=bool(pages), **options)
    if not result.success or not result.pages:
        raise ValueError("Unable to read PDF")
    if pages and any(w.get("code") == "OCR_FAILED" for w in result.warnings):
        raise SystemExit(78)
    native = {}
    for item in result.pages:
        number = item["pageNumber"]
        if pages and number not in pages:
            continue
        text = re.sub(r"!\[image\]\(image_\d+\.\w+\)", "", item["markdown"]).strip()
        if text:
            native[number] = text
    if pages:
        return json.dumps(native, ensure_ascii=False)
    images = await asyncio.to_thread(raster_pages, data)
    scans = sorted(images - native.keys())
    if not native and not scans:
        raise ValueError("Empty PDF")
    return json.dumps({"native": native, "scans": scans}, ensure_ascii=False)


def render_page(data: bytes) -> None:
    page = int(sys.argv[2])
    if not 1 <= page <= 100000:
        raise ValueError("Invalid page")
    image = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "pdftoppm",
            "-singlefile",
            "-scale-to",
            "1440",
            "-jpeg",
            "-f",
            str(page),
            "-l",
            str(page),
            "-",
        ],
        input=data,
        capture_output=True,
        timeout=15,
        check=True,
    ).stdout
    if not image.startswith(b"\xff\xd8") or len(image) > 2097152:
        raise ValueError("Cannot render page")
    print(json.dumps({"text": base64.b64encode(image).decode(), "warnings": 0}))


def document_title(data: bytes, markdown: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive, archive.open("word/document.xml") as stream:
        first, end, _ = stream.read(65536).partition(b"</w:p>")
    if end and b'<w:pStyle w:val="Title"/>' in first:
        runs = re.findall(rb"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", first)
        title = unescape(b"".join(runs).decode("utf-8", errors="replace")).strip()
        if title and markdown.partition("\n")[0].strip() == title:
            return "# " + markdown
    return markdown


async def parse() -> None:
    root = Path(__file__).parent
    config = KordocConfig(
        cli=root / "node_modules/kordoc/dist/cli.js",
        env={
            "KORDOC_OFFLINE": "1",
            "KORDOC_MODEL_CACHE": os.getenv("KORDOC_MODEL_CACHE", "/models"),
        },
        max_worker_rss_bytes=1024**3,
        max_response_bytes=32 * 1024**2,
        request_timeout=55,
    )
    data = sys.stdin.buffer.read(20 * 1024**2 + 1)
    if len(data) > 20 * 1024**2:
        raise ValueError("Input too large")
    if sys.argv[1] == ".preview":
        await asyncio.to_thread(render_page, data)
        return
    async with AsyncKordocClient(config) as client:
        if sys.argv[1] == ".pdf":
            text = await pdf_content(client, data, [int(n) for n in sys.argv[2:]])
            print(json.dumps({"text": text, "warnings": 0}, ensure_ascii=False))
            return
        result = await client.parse_bytes(data, suffix=sys.argv[1], ocr=False)
        text = result.markdown
        if sys.argv[1] == ".docx":
            text = document_title(data, text)
        print(json.dumps({"text": text[:2000000], "warnings": len(result.warnings)}))


if __name__ == "__main__":
    asyncio.run(parse())
