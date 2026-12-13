"""Address single text runs by part and position, or integers by sheet address."""

import io
import posixpath
import re
import zipfile
from xml.etree.ElementTree import tostring
from xml.sax.saxutils import escape

from defusedxml import ElementTree

from app.services.artifacts import office_checks, slide_pictures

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
        for pos, run in enumerate(runs):
            if run.text and run.text.strip() and len(run.text) <= 1000 and len(run) == 0:
                items.append(
                    {
                        "index": len(items),
                        "kind": "word" if ext == "docx" else "slide",
                        "slide": slide,
                        "run": pos + 1,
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


def verify_sheet(before: bytes, after: bytes, changes: list[dict]) -> None:
    a = office_checks.check_office(before, "xlsx")
    b = office_checks.check_office(after, "xlsx")
    name, values, formulas = office_checks.sheet_values(a)
    new_name, new_values, new_formulas = office_checks.sheet_values(b)
    for c in changes:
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
            v = c.find("{*}v")
            if v is not None:
                v.text = ""
        return tostring(root)

    if structure(a) != structure(b):
        raise ValueError("Sheet structure changed")
