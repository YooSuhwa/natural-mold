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


def pdf_sample() -> bytes:
    content = b"BT /F1 15 Tf 24 80 Td (REPORT 73491) Tj ET"
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(
        (
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 160]"
            b"/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
            b"<</Length %d>>\nstream\n" % len(content) + content + b"\nendstream",
        ),
        1,
    ):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n" % index + body + b"\nendobj\n")
    offset = len(data)
    data.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for pos in offsets:
        data.extend(b"%010d 00000 n \n" % pos)
    data.extend(b"trailer\n<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % offset)
    return bytes(data)


class FormatTests(unittest.TestCase):
    def test_native_page_render_and_image_read(self):
        import base64

        pdf = pdf_sample()
        text = json.loads(read_worker(pdf, ".pdf").stdout)["text"]
        self.assertIn("73491", json.loads(text)["native"]["1"])
        rendered = read_worker(pdf, ".preview", 1)
        image = base64.b64decode(json.loads(rendered.stdout)["text"])
        self.assertTrue(image.startswith(b"\xff\xd8"))
        self.assertNotEqual(read_worker(pdf, ".preview", 2).returncode, 0)
        recognized = read_worker(image, ".image")
        self.assertIn("73491", json.loads(recognized.stdout)["text"])

    def test_hwpml_reader(self):
        data = (
            b'<?xml version="1.0"?><HWPML><BODY><SECTION><P><TEXT><CHAR>NEON-17</CHAR>'
            b"</TEXT></P></SECTION></BODY></HWPML>"
        )
        self.assertIn("NEON-17", json.loads(read_worker(data, ".hml").stdout)["text"])


def report_with_image(jpeg: bytes) -> bytes:
    return archive(
        {
            "[Content_Types].xml": "<Types/>",
            "word/document.xml": (
                "<w:document "
                'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<w:body><w:p><w:r><w:t>Annual Report</w:t></w:r></w:p>"
                '<w:p><w:r><w:drawing><a:blip r:embed="rId5"/></w:drawing></w:r></w:p>'
                "</w:body></w:document>"
            ),
            "word/_rels/document.xml.rels": (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId5" Target="media/data.jpeg" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"/>'
                "</Relationships>"
            ),
            "word/media/data.jpeg": jpeg,
        }
    )


class EmbeddedTests(unittest.TestCase):
    def test_figures_respect_ocr_switch_and_page_bounds(self):
        import base64

        jpeg = base64.b64decode(json.loads(read_worker(pdf_sample(), ".preview", 1).stdout)["text"])
        data = report_with_image(jpeg)
        plain = json.loads(read_worker(data, ".docx").stdout)
        self.assertNotIn("73491", plain["text"])
        self.assertIn("그림 1", plain["text"])
        rich = json.loads(read_worker(data, ".docx+ocr").stdout)
        self.assertIn("73491", rich["text"])
        self.assertEqual(rich["ocr"][0]["figure"], 1)
        self.assertNotIn("text", rich["ocr"][0])
        self.assertNotEqual(read_worker(data, ".figure", 2).returncode, 0)
        figure = json.loads(read_worker(data, ".figure", 1).stdout)
        self.assertTrue(base64.b64decode(figure["text"]).startswith(b"\xff\xd8"))
        detail = read_worker(data, ".figure", 1, 1)
        self.assertEqual(detail.returncode, 0)
        self.assertNotEqual(json.loads(detail.stdout)["text"], figure["text"])
        self.assertNotEqual(read_worker(data, ".figure", 1, 6).returncode, 0)
