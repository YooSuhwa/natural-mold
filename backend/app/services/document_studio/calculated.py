"""Fill blank caches for the exact arithmetic supported by the independent sheet checker."""

from decimal import DecimalException

from lxml import etree

from app.services.artifacts import document_properties, office_checks


def populate(data: bytes, parts: dict[str, bytes]) -> bytes:
    path = "xl/worksheets/sheet1.xml"
    if path not in parts or any(n.startswith("_xmlsignatures/") for n in parts):
        return data
    root = etree.fromstring(
        parts[path], parser=etree.XMLParser(resolve_entities=False, no_network=True)
    )
    known: dict[str, str] = {}
    changed = False
    budget = 100000
    try:
        for cell in root.iterfind(".//{*}c"):
            addr = str(cell.attrib["r"])
            if len(known) >= 10000 or addr in known:
                return data
            if cell.get("t", "n") != "n":
                continue
            formula = cell.find("{*}f")
            if formula is None:
                known[addr] = cell.findtext("{*}v") or ""
                continue
            expr = formula.text or ""
            budget -= len(office_checks.addresses(expr[4:-1])) if expr.startswith("SUM(") else 2
            if budget < 0 or formula.attrib:
                return data
            v = cell.find("{*}v")
            if v is None:
                v = etree.SubElement(cell, cell.tag[:-1] + "v")
            if not v.text:
                v.text = str(office_checks.evaluate(expr, known))
                changed = True
            known[addr] = v.text
        if not changed:
            return data
        replacement = etree.tostring(root, encoding="utf-8")
        office_checks.sheet_values({**parts, path: replacement})
    except (DecimalException, KeyError, ValueError):
        return data
    return document_properties.replace_parts(data, {path: replacement})
