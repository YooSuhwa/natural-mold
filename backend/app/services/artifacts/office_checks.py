"""Independent checks for the deliberately narrow Office generation profile."""

import io
import posixpath
import re
import zipfile
from decimal import Decimal, InvalidOperation

from defusedxml import ElementTree

from app.schemas.document_editing import MAX_EDIT_BYTES

MAIN = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}


def read_package(data: bytes) -> dict[str, bytes]:
    if not 0 < len(data) <= MAX_EDIT_BYTES:
        raise ValueError("Invalid package size")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        if (
            len(names) > 2000
            or len(set(names)) != len(names)
            or sum(i.file_size for i in z.infolist()) > 64 * 1024**2
        ):
            raise ValueError("Invalid package")
        if any(
            n.startswith("/")
            or ".." in n.split("/")
            or "\\" in n
            or n.lower().endswith((".bin", ".exe"))
            for n in names
        ):
            raise ValueError("Unsupported part")
        parts = {n: z.read(n) for n in names}
    if "[Content_Types].xml" not in parts:
        raise ValueError("Content types missing")
    for n, b in parts.items():
        if n.endswith((".xml", ".rels")):
            if b"\0" in b or b"<!DOCTYPE" in b or b"<!ENTITY" in b:
                raise ValueError("Unsupported XML")
            root = ElementTree.fromstring(b)
            if n.endswith(".rels"):
                for rel in root:
                    if rel.get("TargetMode") == "External":
                        raise ValueError("External relationship")
                    target = posixpath.normpath(
                        posixpath.join(
                            posixpath.dirname(posixpath.dirname(n)), rel.attrib["Target"]
                        )
                    ).lstrip("/")
                    if target not in parts:
                        raise ValueError("Missing relationship")
    return parts


def addresses(ref: str) -> list[str]:
    m = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,5}):\1([1-9]\d{0,5})", ref.replace("$", ""))
    if not m or not 0 <= int(m[3]) - int(m[2]) < 10000:
        raise ValueError("Unsupported range")
    return [f"{m[1]}{r}" for r in range(int(m[2]), int(m[3]) + 1)]


def number(value: str) -> Decimal:
    result = Decimal(value)
    if not result.is_finite() or abs(result.adjusted()) > 300:
        raise ValueError("Invalid number")
    return result


def evaluate(formula: str, values: dict[str, str]) -> Decimal:
    if m := re.fullmatch(r"SUM\(([^)]+)\)", formula):
        return sum((number(values[a]) for a in addresses(m[1])), Decimal(0))
    if m := re.fullmatch(r"([A-Z]{1,3}\d+)\*([A-Z]{1,3}\d+)", formula):
        return number(values[m[1]]) * number(values[m[2]])
    raise ValueError("Unsupported formula")


def sheet_values(parts: dict[str, bytes]) -> tuple[str, dict[str, str], dict[str, str]]:
    sheets = ElementTree.fromstring(parts[MAIN["xlsx"]]).findall(".//{*}sheet")
    if len(sheets) != 1:
        raise ValueError("Only single sheets supported")
    cells = ElementTree.fromstring(parts["xl/worksheets/sheet1.xml"]).findall(".//{*}c")
    values = {}
    formulas = {}
    if len(cells) > 10000:
        raise ValueError("Sheet too large")
    for c in cells:
        addr = c.attrib["r"]
        if addr in values or c.get("t", "n") not in {"inlineStr", "n"}:
            raise ValueError("Unsupported cell")
        values[addr] = (
            "".join(t.text or "" for t in c.findall(".//{*}t"))
            if c.get("t") == "inlineStr"
            else c.findtext("{*}v") or ""
        )
        if (f := c.find("{*}f")) is not None:
            formulas[addr] = f.text or ""
    # Require every referenced cell to precede the formula in row order.
    known: dict[str, str] = {}
    budget = 100000
    for addr, value in values.items():
        if addr in formulas:
            formula = formulas[addr]
            budget -= len(addresses(formula[4:-1])) if formula.startswith("SUM(") else 2
            if budget < 0 or number(value) != evaluate(formula, known):
                raise ValueError("Stale formula")
        known[addr] = value
    return sheets[0].attrib["name"], values, formulas


def check_sheet(parts: dict[str, bytes]) -> None:
    name, values, _ = sheet_values(parts)
    for path, raw in parts.items():
        if not path.startswith("xl/charts/chart") or not path.endswith(".xml"):
            continue
        chart = ElementTree.fromstring(raw)
        series = chart.findall(".//{*}ser")
        if not series:
            raise ValueError("Missing series")
        for item in series:
            ref = item.find("{*}val/{*}numRef")
            if ref is None:
                raise ValueError("Unsupported series")
            sheet, _, span = (ref.findtext("{*}f") or "").rpartition("!")
            expected = [number(values[a]) for a in addresses(span)]
            pts = ref.findall("{*}numCache/{*}pt")
            cache = {int(p.attrib["idx"]): number(p.findtext("{*}v") or "") for p in pts}
            if (
                sheet not in (name, "'" + name.replace("'", "''") + "'")
                or len(pts) != len(expected)
                or cache != dict(enumerate(expected))
            ):
                raise ValueError("Stale chart")


def check_office(data: bytes, ext: str) -> dict[str, bytes]:
    try:
        parts = read_package(data)
        if MAIN[ext] not in parts:
            raise ValueError("Wrong format")
        if ext == "xlsx":
            check_sheet(parts)
        return parts
    except (
        InvalidOperation,
        KeyError,
        ElementTree.ParseError,
        zipfile.BadZipFile,
        RuntimeError,
        OverflowError,
        OSError,
    ) as e:
        raise ValueError("Invalid Office document") from e
