"""Independent checks for the deliberately narrow Office generation profile."""

import io
import posixpath
import re
import zipfile
from collections.abc import Set
from decimal import Decimal, InvalidOperation
from graphlib import TopologicalSorter
from xml.etree.ElementTree import Element

from defusedxml import ElementTree

from app.schemas.document_editing import MAX_EDIT_BYTES
from app.services.artifacts import sheet_conditions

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


_REF = sheet_conditions.REF


def operands(expr: str) -> tuple[str, list[str]]:
    if len(expr) > 256:
        raise ValueError("Unsupported formula")
    if re.fullmatch(_REF, expr):
        return "ref", [expr.replace("$", "")]
    if match := re.fullmatch(rf"COUNTA?\(({_REF}:{_REF})\)", expr):
        return "count", addresses(match[1])
    if match := re.fullmatch(rf"ABS\(({_REF})(?:-({_REF}))?\)", expr):
        return "abs", [ref.replace("$", "") for ref in match.groups() if ref]
    if match := re.fullmatch(rf"SUM\(({_REF}:{_REF})\)", expr):
        return "sum", addresses(match[1])
    if match := re.fullmatch(rf"({_REF})([*/+-])({_REF})", expr):
        return match[2], [match[i].replace("$", "") for i in (1, 3)]
    if match := re.fullmatch(rf"IFERROR\(({_REF})/({_REF}),0\)", expr):
        return "ratio", [match[i].replace("$", "") for i in (1, 2)]
    if match := re.fullmatch(rf"IF\(({_REF})=0,0,({_REF})/({_REF})\)", expr):
        guard, numerator, denominator = (ref.replace("$", "") for ref in match.groups())
        if guard == denominator:
            return "ratio", [numerator, denominator]
    if expr.startswith("IF("):
        return "label", sheet_conditions.classify(expr)[0]
    if match := sheet_conditions.COUNT.fullmatch(expr):
        return "countif", addresses(match[1])
    raise ValueError("Unsupported formula")


def calculation_order(formulas: dict[str, str]) -> list[str]:
    dependencies = {}
    budget = 100000
    for cell, expr in formulas.items():
        operation, refs = operands(expr)
        budget -= len(refs)
        if budget < 0:
            raise ValueError("Too many cell references")
        dependencies[cell] = [r for r in refs if r in formulas]
        if operation == "ref" and dependencies[cell] and re.fullmatch(_REF, formulas[refs[0]]):
            raise ValueError("Unsupported chained references")
    return list(TopologicalSorter(dependencies).static_order())


def evaluate(
    formula: str, values: dict[str, str], text_cells: Set[str] = frozenset()
) -> Decimal | str:
    operation, refs = operands(formula)
    if operation == "sum":
        return sum((number(values[a]) for a in refs), Decimal(0))
    if operation == "label":
        return sheet_conditions.classify(formula, values, number, text_cells)[1]
    if operation in {"count", "countif"}:
        return sheet_conditions.count(formula, refs, values, number, text_cells)
    first = number(values[refs[0]])
    if operation == "abs":
        return abs(first - number(values[refs[1]])) if len(refs) == 2 else abs(first)
    if operation == "ref":
        return first
    second = number(values[refs[1]])
    if operation == "+":
        return first + second
    if operation == "-":
        return first - second
    if operation == "*":
        return first * second
    if second:
        return first / second
    if operation == "ratio":
        return Decimal(0)
    raise ValueError("Division by zero")


def matches_cache(
    value: str, formula: str, known: dict[str, str], formulas: dict[str, str], text_cells: Set[str]
) -> bool:
    expected = evaluate(formula, known, text_cells)
    if isinstance(expected, str):
        return value == expected
    actual = number(value)
    if actual == expected:
        return True
    operation, refs = operands(formula)
    share_total = operation == "sum" and all(
        "/" in formulas.get(ref, "") and 0 <= number(known[ref]) <= 1 for ref in refs
    )
    if operation in {"/", "ratio"} or share_total:
        return abs(actual - expected) <= abs(expected) * Decimal("5e-15")
    return False


def sheet_values(parts: dict[str, bytes]) -> tuple[str, dict[str, str], dict[str, str]]:
    sheets = ElementTree.fromstring(parts[MAIN["xlsx"]]).findall(".//{*}sheet")
    if len(sheets) != 1:
        raise ValueError("Only single sheets supported")
    cells = ElementTree.fromstring(parts["xl/worksheets/sheet1.xml"]).findall(".//{*}c")
    values = {}
    formulas = {}
    string_results = set()
    text_cells = set()
    if len(cells) > 10000:
        raise ValueError("Sheet too large")
    for c in cells:
        addr = c.attrib["r"]
        cell_type = c.get("t", "n")
        if cell_type in {"inlineStr", "str"}:
            text_cells.add(addr)
        if addr in values or cell_type not in {"inlineStr", "str", "n"}:
            raise ValueError("Unsupported cell")
        values[addr] = (
            "".join(t.text or "" for t in c.findall(".//{*}t"))
            if c.get("t") == "inlineStr"
            else c.findtext("{*}v") or ""
        )
        if (f := c.find("{*}f")) is not None:
            if f.attrib or cell_type == "inlineStr":
                raise ValueError("Unsupported formula")
            formulas[addr] = f.text or ""
            if cell_type == "str":
                string_results.add(addr)
        elif cell_type == "str":
            raise ValueError("Unsupported cell")
    known = {k: v for k, v in values.items() if k not in formulas}
    for addr in calculation_order(formulas):
        if (addr in string_results) != (operands(formulas[addr])[0] == "label"):
            raise ValueError("Incorrect formula result type")
        if not matches_cache(values[addr], formulas[addr], known, formulas, text_cells):
            raise ValueError("Stale formula")
        known[addr] = values[addr]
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
