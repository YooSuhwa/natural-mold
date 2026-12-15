# ruff: noqa: PT009
import json
import os
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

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
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as container:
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

    def test_slide_chart_is_read_with_its_categories_and_values(self):
        source = archive(
            {
                "[Content_Types].xml": "<Types/>",
                "ppt/presentation.xml": '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
                "ppt/slides/slide1.xml": (
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                    'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>출고 자료</a:t></a:r></a:p>"
                    "</p:txBody></p:sp><p:graphicFrame><a:graphic><a:graphicData "
                    'uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
                    '<c:chart r:id="rId2"/></a:graphicData></a:graphic></p:graphicFrame>'
                    "</p:spTree></p:cSld></p:sld>"
                ),
                "ppt/slides/_rels/slide1.xml.rels": (
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId2" Target="../charts/chart1.xml" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"/>'
                    "</Relationships>"
                ),
                "ppt/charts/chart1.xml": (
                    '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">'
                    '<c:chart><c:plotArea><c:barChart><c:barDir val="col"/><c:ser>'
                    '<c:tx><c:v>수량</c:v></c:tx><c:cat><c:strLit><c:ptCount val="2"/>'
                    '<c:pt idx="0"><c:v>서울</c:v></c:pt><c:pt idx="1"><c:v>대전</c:v></c:pt>'
                    '</c:strLit></c:cat><c:val><c:numLit><c:ptCount val="2"/>'
                    '<c:pt idx="0"><c:v>130</c:v></c:pt><c:pt idx="1"><c:v>85</c:v></c:pt>'
                    "</c:numLit></c:val></c:ser></c:barChart></c:plotArea></c:chart></c:chartSpace>"
                ),
            }
        )
        result = read_worker(source, ".pptx")
        self.assertEqual(result.returncode, 0, result.stderr[-300:])
        actual = json.loads(result.stdout)
        self.assertEqual(actual["warnings"], 0, actual)
        for expected in ("출고 자료", "수량", "| 서울 | 130 |", "| 대전 | 85 |"):
            self.assertIn(expected, actual["text"])

    def test_wrong_document_type_is_rejected(self):
        self.assertNotEqual(read_worker(docx(), ".xlsx").returncode, 0)


def pdf_sample(page_count: int = 1) -> bytes:
    content = b"BT /F1 15 Tf 24 80 Td (REPORT 73491) Tj ET"
    if page_count > 1:
        content += b" BT /F1 8 Tf 24 6 Td (Revision BLUE-2608) Tj ET"
    kids = b" ".join(b"%d 0 R" % number for number in range(5, page_count + 5))
    page = (
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 160]"
        b"/Resources<</Font<</F1 3 0 R>>>>/Contents 4 0 R>>"
    )
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(
        (
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[%s]/Count %d>>" % (kids, page_count),
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
            b"<</Length %d>>\nstream\n" % len(content) + content + b"\nendstream",
            *([page] * page_count),
        ),
        1,
    ):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n" % index + body + b"\nendobj\n")
    offset = len(data)
    size = len(offsets) + 1
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for pos in offsets:
        data.extend(b"%010d 00000 n \n" % pos)
    data.extend(b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (size, offset))
    return bytes(data)


class FormatTests(unittest.TestCase):
    def test_repeated_revision_is_readable_on_each_page(self):
        result = read_worker(pdf_sample(9), ".pdf")
        native = json.loads(json.loads(result.stdout)["text"])["native"]
        for page_number in range(1, 10):
            self.assertIn("BLUE-2608", native[str(page_number)])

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


def report_with_image(jpeg: bytes, *, copies: int = 1) -> bytes:
    return archive(
        {
            "[Content_Types].xml": "<Types/>",
            "word/document.xml": (
                "<w:document "
                'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<w:body><w:p><w:r><w:t>Annual Report</w:t></w:r></w:p>"
                + '<w:p><w:r><w:drawing><a:blip r:embed="rId5"/></w:drawing></w:r></w:p>' * copies
                + "</w:body></w:document>"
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

    def test_repeated_image_uses_one_ocr_excerpt(self):
        import base64

        jpeg = base64.b64decode(json.loads(read_worker(pdf_sample(), ".preview", 1).stdout)["text"])
        data = report_with_image(jpeg, copies=3)
        rich = json.loads(read_worker(data, ".docx+ocr").stdout)
        self.assertEqual(rich["text"].count("73491"), 1)
        self.assertEqual(rich["text"].count("[그림 1]"), 3)

    def test_failed_embedded_scan_preserves_native_with_warning(self):
        data = report_with_image(b"invalid image")
        rich = json.loads(read_worker(data, ".docx+ocr").stdout)
        self.assertIn("Annual Report", rich["text"])
        self.assertIn("자동 인식 실패", rich["text"])
        self.assertGreater(rich["warnings"], 0)

    def test_oversized_embedded_image_cannot_be_rendered(self):
        import base64

        jpeg = base64.b64decode(json.loads(read_worker(pdf_sample(), ".preview", 1).stdout)["text"])
        data = report_with_image(jpeg + bytes(20 * 1024**2))
        self.assertLess(len(data), 20 * 1024**2)
        self.assertNotEqual(read_worker(data, ".figure", 1).returncode, 0)
        rich = json.loads(read_worker(data, ".docx+ocr").stdout)
        self.assertGreater(rich["warnings"], 0)

    def test_zoom_uses_the_same_orientation_as_the_whole_figure(self):
        import base64

        def sharp(script: str, data: bytes = b"") -> bytes:
            return subprocess.run(  # noqa: S603
                ["node", "-e", "const sharp=require('sharp');" + script],  # noqa: S607
                cwd=ROOT,
                input=data,
                capture_output=True,
                check=True,
                timeout=10,
            ).stdout

        jpeg = sharp(
            "sharp({create:{width:140,height:80,channels:3,background:'red'}})"
            ".withMetadata({orientation:6}).jpeg().pipe(process.stdout)"
        )
        data = report_with_image(jpeg)
        for region in ((), (1,), (5,)):
            image = json.loads(read_worker(data, ".figure", 1, *region).stdout)["text"]
            dims = sharp(
                "sharp(require('fs').readFileSync(0)).metadata().then("
                "m=>console.log(m.width,m.height))",
                base64.b64decode(image),
            )
            width, height = map(int, dims.split())
            self.assertLess(width, height)

    def test_picture_without_lettering_is_not_a_damaged_document(self):
        jpeg = subprocess.run(  # noqa: S603
            [  # noqa: S607
                "node",
                "-e",
                "require('sharp')({create:{width:120,height:60,channels:3,background:'blue'}})"
                ".jpeg().pipe(process.stdout)",
            ],
            cwd=ROOT,
            capture_output=True,
            check=True,
            timeout=10,
        ).stdout
        rich = json.loads(read_worker(report_with_image(jpeg), ".docx+ocr").stdout)
        self.assertEqual(rich["warnings"], 0)
        self.assertIn("인식된 글자 없음", rich["text"])
        self.assertEqual(rich["ocr"], [])
