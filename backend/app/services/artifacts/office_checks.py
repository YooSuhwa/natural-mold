"""Independent checks for the deliberately narrow Office generation profile."""

import io
import posixpath
import re
import zipfile
from decimal import Decimal, InvalidOperation
from xml.etree.ElementTree import Element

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


def cell_reference(expr: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,5}", expr))


def evaluate(formula: str, values: dict[str, str]) -> Decimal:
    if cell_reference(formula):
        return number(values[formula])
    if m := re.fullmatch(r"SUM\(([^)]+)\)", formula):
        return sum((number(values[a]) for a in addresses(m[1])), Decimal(0))
    if m := re.fullmatch(r"([A-Z]{1,3}\d+)\*([A-Z]{1,3}\d+)", formula):
        return number(values[m[1]]) * number(values[m[2]])
    if m := re.fullmatch(r"([A-Z]{1,3}\d+)/([A-Z]{1,3}\d+)", formula):
        denominator = number(values[m[2]])
        if not denominator:
            raise ValueError("Division by zero")
        return number(values[m[1]]) / denominator
    raise ValueError("Unsupported formula")


def matches_cache(value: str, formula: str, known: dict[str, str]) -> bool:
    expected = evaluate(formula, known)
    actual = number(value)
    if "/" in formula:
        return abs(actual - expected) <= abs(expected) * Decimal("5e-15")
    return actual == expected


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
    known: dict[str, str] = {}
    budget = 100000
    aliases = {a for a, f in formulas.items() if cell_reference(f)}
    for addr in [a for a in values if a not in aliases] + list(aliases):
        value = values[addr]
        if addr in formulas:
            formula = formulas[addr]
            if addr in aliases and formula in aliases:
                raise ValueError("Unsupported chained references")
            budget -= len(addresses(formula[4:-1])) if formula.startswith("SUM(") else 2
            if budget < 0 or not matches_cache(value, formula, known):
                raise ValueError("Stale formula")
        known[addr] = value
    return sheets[0].attrib["name"], values, formulas


def chart_points(chart, name: str, values: dict[str, str]):
    series = chart.findall(".//{*}ser")
    if not 1 <= len(series) <= 32:
        raise ValueError("Missing or excessive series")
    for item in series:
        refs = item.findall("{*}val/{*}numRef")
        if len(refs) != 1:
            raise ValueError("Unsupported series")
        labels = item.find("{*}cat")
        pairs = [(refs[0], "num")]
        if labels is not None:
            categories = labels.findall("{*}strRef")
            if len(categories) != 1:
                raise ValueError("Unsupported categories")
            pairs.append((categories[0], "str"))
        length = None
        for ref, kind in pairs:
            sheet, _, span = (ref.findtext("{*}f") or "").rpartition("!")
            cells = addresses(span)
            caches = ref.findall("{*}" + kind + "Cache")
            if (
                sheet not in (name, "'" + name.replace("'", "''") + "'")
                or len(caches) != 1
                or len(ref.findall("{*}f")) != 1
                or (length is not None and length != len(cells))
            ):
                raise ValueError("Unsupported chart reference")
            length = len(cells)
            count = caches[0].find("{*}ptCount")
            pts = caches[0].findall("{*}pt")
            if len(pts) != length or (count is not None and count.get("val") != str(length)):
                raise ValueError("Stale chart size")
            for i, point in enumerate(pts):
                nodes = point.findall("{*}v")
                if point.get("idx") != str(i) or len(nodes) != 1 or len(nodes[0]):
                    raise ValueError("Stale chart index")
                node = nodes[0]
                value = values[cells[i]]
                if kind == "str":
                    if node.text != value:
                        raise ValueError("Stale chart category")
                else:
                    yield node, value


def check_sheet(parts: dict[str, bytes]) -> None:
    name, values, _ = sheet_values(parts)
    for path, raw in parts.items():
        if path.startswith("xl/charts/chart") and path.endswith(".xml"):
            chart = ElementTree.fromstring(raw)
            for node, value in chart_points(chart, name, values):
                if number(node.text or "") != number(value):
                    raise ValueError("Stale chart")


def check_word_tables(root: Element, expected: list[list[list[str]]]) -> None:
    tables = root.findall(".//{*}tbl")
    if len(tables) != len(expected):
        raise ValueError("Word table count mismatch")
    for table, grid in zip(tables, expected, strict=True):
        cells = [
            [
                "".join(t.text or "" for t in cell.findall(".//{*}t"))
                for cell in row.findall("{*}tc")
            ]
            for row in table.findall("{*}tr")
        ]
        if cells != grid or any(
            node.tag.rsplit("}", 1)[-1]
            in {"gridSpan", "vMerge", "hMerge", "gridBefore", "gridAfter"}
            for node in table.iter()
        ):
            raise ValueError("Word table cell mismatch")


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
