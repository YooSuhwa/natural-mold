"""Address single text runs by part and position, or integers by sheet address."""

import io
import posixpath
import re
import zipfile
from decimal import InvalidOperation
from xml.etree.ElementTree import tostring
from xml.sax.saxutils import escape

from defusedxml import ElementTree
from lxml import etree

from app.services.artifacts import office_checks, sheet_dates, slide_pictures, slide_text

TEXT = re.compile(rb"<(\w+):t(?:\s+[^<>]*)?>([^<]*)</\1:t>")
INTEGER = re.compile(r"-?(0|[1-9][0-9]{0,11})")


def slides(parts: dict, ext: str) -> list[str]:
    if ext == "docx":
        return ["word/document.xml"]
    root = ElementTree.fromstring(parts["ppt/presentation.xml"])
    paths = {name for name in parts if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)}
    ids = root.findall("{*}sldIdLst/{*}sldId")
    if not ids and len(paths) == 1:
        return list(paths)
    mapping = {}
    for entry in ElementTree.fromstring(parts["ppt/_rels/presentation.xml.rels"]):
        if entry.get("Type") != slide_pictures.REL + "/slide":
            continue
        key = entry.attrib["Id"]
        if key in mapping:
            raise ValueError("Duplicate slide id")
        mapping[key] = posixpath.normpath(posixpath.join("ppt", entry.attrib["Target"])).lstrip("/")
    order = [mapping[el.attrib["{" + slide_pictures.REL + "}id"]] for el in ids]
    if set(order) != paths or len(order) != len(paths):
        raise ValueError("Ambiguous slide order")
    return order


def fields(data: bytes, ext: str) -> list[dict]:
    parts = office_checks.check_office(data, ext)
    if any("_xmlsignatures" in name.lower() for name in parts):
        raise ValueError("Signed package")
    items = []
    if ext == "xlsx":
        from app.services.document_studio import workbook

        if workbook.is_dashboard(parts):
            return workbook.fields(parts)
        name, values, formulas = office_checks.sheet_values(parts)
        for address, value in values.items():
            if (
                address not in formulas
                and INTEGER.fullmatch(value)
                and re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,5}", address)
            ):
                items.append(
                    {
                        "index": len(items),
                        "kind": "number",
                        "sheet": name,
                        "address": address,
                        "value": value,
                    }
                )
        return items
    for slide, path in enumerate(slides(parts, ext), 1):
        root = ElementTree.fromstring(parts[path])
        runs = root.findall(".//{*}t")
        if len(runs) != len(TEXT.findall(parts[path])):
            raise ValueError("Unsupported runs")
        titles = (
            {
                text
                for shape in root.findall(".//{*}sp")
                if shape.find("{*}nvSpPr/{*}cNvPr[@name='제목']") is not None
                or shape.find("{*}nvSpPr/{*}nvPr/{*}ph[@type='title']") is not None
                for text in shape.findall(".//{*}t")
            }
            if ext == "pptx"
            else set()
        )
        for pos, run in enumerate(runs):
            if run.text and run.text.strip() and len(run.text) <= 1000 and len(run) == 0:
                items.append(
                    {
                        "index": len(items),
                        "kind": "word" if ext == "docx" else "slide",
                        "slide": slide,
                        "run": pos + 1,
                        **({"role": "title"} if run in titles else {}),
                        "value": run.text,
                    }
                )
    if ext == "pptx":
        for _, target in slide_pictures.targets(parts, slides(parts, ext)):
            items.append({"index": len(items), **target})
    return items


def replace_runs(data: bytes, ext: str, changes: list[dict]) -> bytes:
    parts = office_checks.check_office(data, ext)
    pictures = [c for c in changes if c.get("kind") == "picture"]
    if pictures:
        if ext != "pptx":
            raise ValueError
        slide_pictures.replace(parts, slides(parts, ext), pictures)
        changes = [c for c in changes if c.get("kind") != "picture"]
    for slide, path in enumerate(slides(parts, ext), 1):
        changes_here = [c for c in changes if c["slide"] == slide]
        if not changes_here:
            continue
        raw = parts[path]
        expected = ElementTree.fromstring(raw)
        runs = expected.findall(".//{*}t")
        matches = list(TEXT.finditer(raw))
        for c in sorted(changes_here, key=lambda c: c["run"], reverse=True):
            pos = c["run"] - 1
            if runs[pos].text != c["before"]:
                raise ValueError("Text changed")
            if ext == "pptx" and len(c["after"]) > len(c["before"]):
                slide_text.check_growth(
                    parts["ppt/presentation.xml"], expected, runs[pos], c["after"]
                )
            runs[pos].text = c["after"]
            start, end = matches[pos].span(2)
            raw = raw[:start] + escape(c["after"]).encode() + raw[end:]
        if tostring(expected) != tostring(ElementTree.fromstring(raw)):
            raise ValueError("Outside target")
        parts[path] = raw
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path, content in parts.items():
            z.writestr(path, content)
    return output.getvalue()


CHART_VALUE = re.compile(rb"<((?:\w+:)?v)>([^<]*)</\1>")


def refresh_chart(raw: bytes, name: str, values: dict[str, str]) -> bytes:
    chart = ElementTree.fromstring(raw)
    replacements = {}
    for node, value in office_checks.chart_points(chart, name, values):
        if office_checks.number(node.text or "") != office_checks.number(value):
            replacements[node] = value
    if not replacements:
        return raw
    nodes = chart.findall(".//{*}v")
    matches = list(CHART_VALUE.finditer(raw))
    out = bytearray()
    cursor = 0
    for node, match in zip(nodes, matches, strict=True):
        if node in replacements:
            start, end = match.span(2)
            out.extend(raw[cursor:start])
            node.text = replacements[node]
            out.extend(replacements[node].encode("ascii"))
            cursor = end
    out.extend(raw[cursor:])
    if tostring(chart) != tostring(ElementTree.fromstring(bytes(out))):
        raise ValueError("Unexpected chart changes")
    return bytes(out)


def verify_sheet(before: bytes, after: bytes, changes: list[dict]) -> bytes:
    a = office_checks.check_office(before, "xlsx")
    try:
        b = office_checks.read_package(after)
        return checked_sheet_edit(a, b, changes, after)
    except (
        InvalidOperation,
        KeyError,
        ElementTree.ParseError,
        zipfile.BadZipFile,
        RuntimeError,
        OverflowError,
        OSError,
    ) as exc:
        raise ValueError("Invalid Excel document") from exc


def refresh_unchanged_caches(
    parts: dict, values: dict[str, str], formulas: dict[str, str], changes: list[dict]
) -> bool:
    """Recompute dependent cells only when the engine left their verified old caches intact."""
    changed = {c["address"]: c["after"] for c in changes}
    inputs = {**values, **changed}
    affected = set(changed)
    path = "xl/worksheets/sheet1.xml"
    root = etree.fromstring(
        parts[path], parser=etree.XMLParser(resolve_entities=False, no_network=True)
    )
    text_cells = {
        str(c.get("r")) for c in root.iterfind(".//{*}c") if c.get("t") in {"inlineStr", "str"}
    }
    eligible = {}
    for cell in office_checks.calculation_order(formulas):
        _, refs = office_checks.operands(formulas[cell])
        if affected.isdisjoint(refs):
            continue
        expected = str(office_checks.evaluate(formulas[cell], inputs, text_cells))
        inputs[cell] = expected
        affected.add(cell)
        if expected != values[cell]:
            eligible[cell] = formulas[cell]
    if not eligible:
        return False
    updated = False
    for cell in root.iterfind(".//{*}c"):
        address = str(cell.attrib["r"])
        if address not in eligible or cell.findtext("{*}f") != eligible[address]:
            continue
        cached = cell.find("{*}v")
        if cached is not None and cached.text == values[address]:
            cached.text = inputs[address]
            updated = True
    if updated:
        parts[path] = etree.tostring(root, encoding="UTF-8")
    return updated


def checked_sheet_edit(a: dict, b: dict, changes: list[dict], after: bytes) -> bytes:
    name, values, formulas = office_checks.sheet_values(a)
    updated = refresh_unchanged_caches(b, values, formulas, changes)
    new_name, new_values, new_formulas = office_checks.sheet_values(b)
    for c in changes:
        if values[c["address"]] != c["before"] or c["address"] in formulas:
            raise ValueError("Target changed")
        values[c["address"]] = c["after"]

    def literals(cells):
        return {k: v for k, v in cells.items() if k not in formulas}

    if name != new_name or formulas != new_formulas or literals(values) != literals(new_values):
        raise ValueError("Outside target")
    if a.keys() != b.keys() or any(
        a[p] != b[p] for p in a if p not in ("xl/worksheets/sheet1.xml", "docProps/core.xml")
    ):
        raise ValueError("Other parts changed")

    def structure(parts):
        root = ElementTree.fromstring(parts["xl/worksheets/sheet1.xml"])
        for c in root.findall(".//{*}c"):
            if c.get("t") == "n":
                del c.attrib["t"]
            v = c.find("{*}v")
            if v is not None:
                v.text = ""
        return tostring(root)

    if structure(a) != structure(b):
        raise ValueError("Sheet structure changed")

    for path in b:
        if path.startswith("xl/charts/chart") and path.endswith(".xml"):
            raw = refresh_chart(b[path], name, new_values)
            if raw != b[path]:
                b[path] = raw
                updated = True
    if updated:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, content in b.items():
                archive.writestr(path, content)
        after = out.getvalue()
    office_checks.check_office(after, "xlsx")
    return after


def sheet_context(data: bytes) -> dict:
    """Labels and checked formula results never participate in edit indexing."""
    from app.services.document_studio import workbook

    parts = office_checks.check_office(data, "xlsx")
    if workbook.is_dashboard(parts):
        return {}
    name, values, formulas = office_checks.sheet_values(parts)
    return {
        "sheet": name,
        "labels": {
            k: v[:160]
            for k, v in values.items()
            if v and k not in formulas and not INTEGER.fullmatch(v)
        }
        | sheet_dates.date_labels(parts, values),
        "calculated": {k: {"formula": f, "value": values[k]} for k, f in formulas.items()},
    }
