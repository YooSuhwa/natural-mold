import io
import os

import pytest
from fastapi import HTTPException
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.config import settings
from app.services.artifacts import document_engine, structured_edits


def sample(with_text: bool = True) -> bytes:
    doc = PdfWriter()
    page = doc.add_blank_page(width=300, height=220)
    page.rotate(90)
    if with_text:
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 18 Tf 50 90 Td (Review date) Tj ET")
        page[NameObject("/Contents")] = doc._add_object(stream)
    buf = io.BytesIO()
    doc.write(buf)
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_HANGUL_IMAGE"), reason="Requires PDF worker")
async def test_real_pdf_highlight_rotated(monkeypatch):
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "app_env", "dev")
    before = sample()
    fields = await structured_edits.get_fields(before, "pdf")
    assert len(fields) == 1 and fields[0]["value"] == "Review date"
    changes = [{"index": 0, "before": "Review date", "after": "highlight"}]
    after = await document_engine.run("edit", "pdf", "pdf", before, changes=changes)
    assert after.startswith(before)
    reader = PdfReader(io.BytesIO(after))
    page = reader.pages[0]
    assert page.rotation == 90 and len(page.annotations or []) == 1
    assert page.extract_text() == "Review date"
    assert page.annotations[0].get_object()["/Rect"] == pytest.approx(fields[0]["rect"], abs=0.001)
    with pytest.raises(HTTPException, match="PDF_NO_TEXT"):
        await structured_edits.get_fields(sample(False), "pdf")
