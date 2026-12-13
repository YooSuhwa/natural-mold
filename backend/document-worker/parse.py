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


def parse() -> None:
    data = sys.stdin.buffer.read(20 * 1024**2 + 1)
    if len(data) > 20 * 1024**2:
        raise ValueError("Input too large")
    suffix = sys.argv[1]
    if suffix == ".preview":
        render_page(data)
        return
    child = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "node",
            "--max-old-space-size=512",
            str(Path(__file__).with_name("engine.mjs")),
            *sys.argv[1:],
        ],
        input=data,
        stdout=subprocess.PIPE,
        env={
            "PATH": os.environ["PATH"],
            "KORDOC_OFFLINE": "1",
            "KORDOC_MODEL_CACHE": os.getenv("KORDOC_MODEL_CACHE", "/models"),
        },
        timeout=55,
    )
    if child.returncode:
        raise SystemExit(137 if child.returncode < 0 else child.returncode)
    result = json.loads(child.stdout)
    if suffix == ".pdf" and len(sys.argv) == 2:
        native = json.loads(result["text"])
        scans = sorted(raster_pages(data) - {int(key) for key in native})
        if not native and not scans:
            raise ValueError("Empty PDF")
        result["text"] = json.dumps({"native": native, "scans": scans}, ensure_ascii=False)
    if suffix == ".docx":
        result["text"] = document_title(data, result["text"])
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parse()
