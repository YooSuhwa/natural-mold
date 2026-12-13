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
    suffix = sys.argv[1].removesuffix("+ocr")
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
        images = raster_pages(data) | set(result.pop("degraded", []))
        text_pages = {int(key) for key in native}
        scans = sorted(images - text_pages)
        mixed = sorted(images & text_pages)
        if not native and not scans:
            raise ValueError("Empty PDF")
        result["text"] = json.dumps(
            {"native": native, "scans": scans, "mixed": mixed}, ensure_ascii=False
        )
    if suffix == ".docx":
        result["text"] = document_title(data, result["text"])
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parse()
