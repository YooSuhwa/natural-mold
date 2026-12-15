"""Predict the printed values of a validated, single-sheet workbook."""

import math
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from defusedxml import ElementTree
from xlsxwriter.utility import xl_cell_to_rowcol, xl_pixel_width

from app.services.artifacts import document_properties, sheet_dates

_SHEET = "xl/worksheets/sheet1.xml"
_FORMATS = {
    "0": "General",
    "1": "0",
    "2": "0.00",
    "3": "#,##0",
    "4": "#,##0.00",
    "9": "0%",
    "10": "0.00%",
    "14": "m/d/yy",
}
_NUMBER = re.compile(r'("[^"]*"|[+-])?(#,##)?0(\.0{1,8})?(%)?("[^"]*")?')
_DATE = re.compile(r"(?:yyyy|yy|mm|dd|m|d|[-./ ])+", re.I)


def _format(raw: str, code: str, iso: str | None) -> str:
    if not raw or code == "General":
        return raw
    if iso and _DATE.fullmatch(code):
        value = date.fromisoformat(iso)
        parts = {
            "yyyy": iso[:4],
            "yy": iso[2:4],
            "mm": iso[5:7],
            "dd": iso[8:],
            "m": str(value.month),
            "d": str(value.day),
        }
        return re.sub("yyyy|yy|mm|dd|m|d", lambda m: parts[m[0]], code.lower())
    if len(raw) > 64 or len(code) > 160:
        raise ValueError("Invalid numeric format")
    try:
        number = Decimal(raw)
        if not number.is_finite() or abs(number.adjusted()) > 24:
            raise ValueError("Unsupported numeric range")
        sections = code.split(";")
        slot = 2 if not number and len(sections) >= 3 else int(number < 0 and len(sections) >= 2)
        match = _NUMBER.fullmatch(sections[slot])
        if not match:
            raise ValueError("Unsupported print format")
        prefix, grouped, decimals, percent, suffix = match.groups("")
        places = max(len(decimals) - 1, 0)
        scaled = abs(number) * (100 if percent else 1)
        rounded = scaled.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
        digits = format(rounded, f"{',' if grouped else ''}.{places}f")
        sign = "-" if number < 0 and not slot else ""
        return sign + prefix.strip('"') + digits + percent + suffix.strip('"')
    except InvalidOperation as exc:
        raise ValueError("Invalid numeric cell") from exc


def _fit_labels(sheet: ET.Element, data: bytes, widths: dict[int, int]) -> bytes:
    changed = False
    for col in sheet.findall("{*}cols/{*}col"):
        index = int(col.attrib["min"])
        if index not in widths or col.get("max") != col.get("min"):
            continue
        width = float(col.get("width", "8.43"))
        if width < widths[index] <= 36:
            col.set("width", str(widths[index]))
            changed = True
    if not changed:
        return data
    return document_properties.replace_parts(data, {_SHEET: ET.tostring(sheet, encoding="utf-8")})


def layout(
    data: bytes, parts: dict[str, bytes], values: dict[str, str], *, fit: bool
) -> tuple[bytes, str]:
    if "xl/styles.xml" not in parts:
        return data, "".join(values.values())
    sheet = ElementTree.fromstring(parts[_SHEET])
    styles = ElementTree.fromstring(parts["xl/styles.xml"])
    formats = _FORMATS.copy()
    for fmt in styles.findall("{*}numFmts/{*}numFmt"):
        formats[fmt.attrib["numFmtId"]] = fmt.attrib["formatCode"]
    refs = styles.findall("{*}cellXfs/{*}xf")
    days = sheet_dates.date_labels(parts, values)
    merged = {m.attrib["ref"].split(":")[0] for m in sheet.findall("{*}mergeCells/{*}mergeCell")}
    text: list[str] = []
    widths: dict[int, int] = {}
    for cell in sheet.iterfind(".//{*}c"):
        key = cell.attrib["r"]
        value = values[key]
        if not value:
            continue
        index = int(cell.get("s", "0"))
        if not 0 <= index < len(refs):
            raise ValueError("Invalid cell style")
        style = refs[index]
        if cell.get("t", "n") == "n":
            value = _format(value, formats[style.get("numFmtId", "0")], days.get(key))
        text.append(value)
        align = style.find("{*}alignment")
        if (
            not fit
            or key in merged
            or not 1 <= len(value) <= 32
            or (align is not None and align.get("wrapText") in {"1", "true"})
        ):
            continue
        if not re.fullmatch("[A-Z]{1,3}[1-9][0-9]{0,6}", key):
            raise ValueError("Invalid cell reference")
        col = xl_cell_to_rowcol(key)[1] + 1
        # GenOffice clips single-line Korean labels rather than wrapping them.
        pixels = sum(14 if ord(c) > 255 else xl_pixel_width(c) for c in value)
        widths[col] = max(widths.get(col, 0), math.ceil((pixels + 9) / 7))
    return _fit_labels(sheet, data, widths), "".join(text)
