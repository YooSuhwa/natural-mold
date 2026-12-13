import asyncio
import base64
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import unescape

from kordoc import AsyncKordocClient, KordocConfig


def recognize(data: bytes, pages: list[int]) -> None:
    if not pages or len(pages) > 8 or min(pages) < 1 or max(pages) > 100000:
        raise ValueError("Invalid page selection")
    languages = subprocess.run(  # noqa: S603
        ["tesseract", "--list-langs"],  # noqa: S607
        capture_output=True,
        timeout=5,
    )
    if languages.returncode or not {b"kor", b"eng"}.issubset(languages.stdout.splitlines()):
        raise SystemExit(78)
    results = {}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "source.pdf"
        path.write_bytes(data)
        for page in pages:
            image = subprocess.run(  # noqa: S603
                [  # noqa: S607
                    "pdftoppm",
                    "-singlefile",
                    "-scale-to",
                    "3000",
                    "-gray",
                    "-f",
                    str(page),
                    "-l",
                    str(page),
                    str(path),
                ],  # noqa: S607
                capture_output=True,
                timeout=10,
                check=True,
            ).stdout
            result = subprocess.run(  # noqa: S603
                ["tesseract", "stdin", "stdout", "-l", "eng+kor"],  # noqa: S607
                input=image,
                capture_output=True,
                timeout=15,
                check=True,
            )
            results[page] = result.stdout.decode().strip()[:50000]
    print(json.dumps({"text": json.dumps(results, ensure_ascii=False), "warnings": 0}))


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
    if sys.argv[1] == ".pdf":
        recognize(data, [int(n) for n in sys.argv[2:]])
        return
    async with AsyncKordocClient(config) as client:
        result = await client.parse_bytes(data, suffix=sys.argv[1], ocr=False)
        text = result.markdown
        if sys.argv[1] == ".docx":
            text = document_title(data, text)
        print(json.dumps({"text": text[:2000000], "warnings": len(result.warnings)}))


if __name__ == "__main__":
    asyncio.run(parse())
