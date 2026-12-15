"""Add human-readable dates to saved-sheet context without changing editable cell indices."""

import re
from datetime import date, timedelta

from defusedxml import ElementTree

_CUSTOM_DATE = re.compile(
    r'(?:\[\$-[0-9a-f]+\])?(?:[-ymda. /()]|"[^"]*")+',
    re.I,
)


def _date_format(fmt: str) -> bool:
    tokens = re.sub(r'"[^"]*"|\[[^\]]*\]', "", fmt.lower())
    return bool("d" in tokens and "m" in tokens and _CUSTOM_DATE.fullmatch(fmt))


def date_labels(parts: dict[str, bytes], values: dict[str, str]) -> dict[str, str]:
    raw = parts.get("xl/styles.xml")
    if not raw:
        return {}
    styles = ElementTree.fromstring(raw)
    date_formats = {"14", "15", "16", "17", "22"}
    for fmt in styles.findall("{*}numFmts/{*}numFmt"):
        code = fmt.get("formatCode", "")
        if len(code) <= 160 and _date_format(code) and fmt.get("numFmtId"):
            date_formats.add(fmt.attrib["numFmtId"])
    date_styles = {
        str(i)
        for i, xf in enumerate(styles.findall("{*}cellXfs/{*}xf"))
        if xf.get("numFmtId") in date_formats
    }
    if not date_styles:
        return {}
    config = ElementTree.fromstring(parts["xl/workbook.xml"]).find("{*}workbookPr")
    modern = config is not None and config.get("date1904") in {"1", "true"}
    sheet = ElementTree.fromstring(parts["xl/worksheets/sheet1.xml"])
    labels = {}
    for cell in sheet.iterfind(".//{*}c"):
        ref = cell.get("r", "")
        value = values.get(ref, "")
        if (
            cell.get("s", "0") not in date_styles
            or cell.get("t", "n") != "n"
            or not re.fullmatch(r"\d{1,7}(?:\.0+)?", value)
        ):
            continue
        serial = int(value.partition(".")[0])
        if modern:
            origin = date(1904, 1, 1)
        elif serial in {0, 60}:
            continue
        else:
            origin = date(1899, 12, 31) if serial < 60 else date(1899, 12, 30)
        if serial <= (date.max - origin).days:
            labels[ref] = (origin + timedelta(days=serial)).isoformat()
    return labels
