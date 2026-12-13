from io import BytesIO
from zipfile import ZipFile

import pytest

from app.services.document_jobs import DOCUMENT_MIMES, PARTS, document_mime


def office(kind: str, extra: str = "") -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as output:
        output.writestr(
            "[Content_Types].xml",
            '<Types><Default Extension="bin" ContentType="binary.macroEnabled.main"/></Types>',
        )
        output.writestr(PARTS[kind], "<xml/>")
        if extra:
            output.writestr(extra, "bad")
    return data.getvalue()


@pytest.mark.parametrize("ext", list(PARTS))
def test_generic_mime_requires_matching_container(ext: str) -> None:
    assert document_mime(f"a.{ext}", "application/octet-stream", office(ext)) == DOCUMENT_MIMES[ext]
    for data in (
        b"invalid",
        office(ext, "../outside"),
        office(ext, "vbaProject.bin"),
        office(ext, "inside.zip"),
    ):
        with pytest.raises(ValueError, match="invalid document"):
            document_mime(f"a.{ext}", "application/octet-stream", data)


def test_reject_swapped_formats() -> None:
    with pytest.raises(ValueError, match="invalid document"):
        document_mime("bad.docx", "application/zip", office("xlsx"))
    with pytest.raises(ValueError, match="invalid document"):
        document_mime("bad.docx", "text/plain", office("docx"))
    with pytest.raises(ValueError, match="invalid document"):
        document_mime("bad.hwp", "application/x-hwp", b"invalid")
