from app.config import settings

DOCUMENT_MIMES = {
    "hwp": "application/x-hwp",
    "hwpx": "application/x-hwpx",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def enabled_formats() -> dict[str, str]:
    allowed = {s.strip().lower() for s in settings.document_parse_formats.split(",")}
    return {k: v for k, v in DOCUMENT_MIMES.items() if k in allowed}
