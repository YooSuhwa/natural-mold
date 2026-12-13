# ruff: noqa: PT009
from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile

from parse import document_title


class DocumentTitleTests(TestCase):
    @staticmethod
    def document(style: str) -> bytes:
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr(
                "word/document.xml",
                f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
                "<w:r><w:t>기획 &amp; </w:t></w:r><w:r><w:t>개발</w:t></w:r></w:p>",
            )
        return data.getvalue()

    def test_preserves_explicit_title_before_first_section(self) -> None:
        text = "기획 & 개발\n\n제품팀\n\n# 이번 주 진행 사항"
        self.assertMultiLineEqual(document_title(self.document("Title"), text), "# " + text)

    def test_does_not_promote_an_unstyled_or_different_first_line(self) -> None:
        text = "기획 & 개발\n\n제품팀"
        self.assertMultiLineEqual(document_title(self.document("Normal"), text), text)
        for other in ("# " + text, "새 문서", ""):
            self.assertMultiLineEqual(document_title(self.document("Title"), other), other)
