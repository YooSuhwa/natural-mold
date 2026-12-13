from app.config import settings

DOCUMENT_MIMES = {
    "xls": "application/vnd.ms-excel",
    "ppt": "application/vnd.ms-powerpoint",
    "odt": "application/vnd.oasis.opendocument.text",
    "hml": "application/x-hwpml",
    "hwp": "application/x-hwp",
    "hwpx": "application/x-hwpx",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def enabled_formats() -> dict[str, str]:
    allowed = {s.strip().lower() for s in settings.document_parse_formats.split(",")}
    return {k: v for k, v in DOCUMENT_MIMES.items() if k in allowed}


OCR_FAILURES = frozenset({"OCR empty", "OCR unavailable", "OCR failed", "OCR limit reached"})


class PdfPages(dict[int, str]):
    """OCR results by page, with the native text from the same verified PDF."""

    def __init__(self, native: dict[int, str], scans: dict[int, str]):
        super().__init__(scans)
        self.native = native
        self.ocr: list[dict[str, int]] = []
