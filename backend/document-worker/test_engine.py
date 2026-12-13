# ruff: noqa: PT009
import json
import os
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).parent


def read_worker(data: bytes, suffix: str, *pages: int):
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(ROOT / "parse.py"), suffix, *map(str, pages)],
        input=data,
        capture_output=True,
        timeout=60,
        env={**os.environ, "KORDOC_OFFLINE": "1"},
    )


def archive(parts: dict[str, bytes | str]) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as container:
        for name, part in parts.items():
            container.writestr(name, part)
    return data.getvalue()


def docx() -> bytes:
    return archive(
        {
            "[Content_Types].xml": "<Types/>",
            "word/document.xml": (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>공고 2026</w:t></w:r></w:p></w:body></w:document>"
            ),
        }
    )


class WorkerTests(unittest.TestCase):
    def test_offline_read_without_sdk(self):
        result = read_worker(docx(), ".docx")
        self.assertEqual(result.returncode, 0, result.stderr[-300:])
        self.assertIn("공고 2026", json.loads(result.stdout)["text"])

    def test_wrong_document_type_is_rejected(self):
        self.assertNotEqual(read_worker(docx(), ".xlsx").returncode, 0)
