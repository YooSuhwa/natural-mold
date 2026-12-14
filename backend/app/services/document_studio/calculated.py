"""Fill blank caches for the exact arithmetic supported by the independent sheet checker."""

from decimal import DecimalException

from lxml import etree

from app.services.artifacts import document_properties, office_checks


def chart_caches(raw: bytes, name: str, values: dict[str, str]) -> bytes:
    chart = etree.fromstring(raw, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    budget = 20000
    changed = False
    for series in chart.iterfind(".//{*}ser"):
        for position, kind in [("cat", "str"), ("val", "num")]:
            group = series.find("{*}" + position)
            if group is None or len(group) != 1:
                continue
            ref = group[0]
            if not isinstance(ref.tag, str) or etree.QName(ref).localname not in {
                "strRef",
                "numRef",
            }:
                continue
            if len(ref) != 1:
                continue
            sheet, _, span = (ref.findtext("{*}f") or "").rpartition("!")
            if sheet not in (name, "'" + name.replace("'", "''") + "'"):
                raise ValueError("Different sheet")
            cells = office_checks.addresses(span)
            budget -= len(cells)
            if budget < 0:
                raise ValueError("Excessive chart points")
            ns = ref.tag[:-6]
            ref.tag = ns + kind + "Ref"
            cache = etree.SubElement(ref, ns + kind + "Cache")
            etree.SubElement(cache, ns + "ptCount", val=str(len(cells)))
            for i, addr in enumerate(cells):
                value = values[addr]
                if len(value) > 512:
                    raise ValueError("Long category")
                point = etree.SubElement(cache, ns + "pt", idx=str(i))
                etree.SubElement(point, ns + "v").text = value
            changed = True
    return etree.tostring(chart, encoding="utf-8") if changed else raw


def populate(data: bytes, parts: dict[str, bytes]) -> bytes:
    path = "xl/worksheets/sheet1.xml"
    if path not in parts or any(n.startswith("_xmlsignatures/") for n in parts):
        return data
    root = etree.fromstring(
        parts[path], parser=etree.XMLParser(resolve_entities=False, no_network=True)
    )
    known: dict[str, str] = {}
    changed = False
    expressions = {}
    targets = {}
    try:
        cells = root.findall(".//{*}c")
        if len(cells) > 10000:
            return data
        for cell in cells:
            addr = str(cell.attrib["r"])
            if addr in known or addr in expressions:
                return data
            if cell.get("t", "n") != "n":
                continue
            formula = cell.find("{*}f")
            if formula is None:
                known[addr] = cell.findtext("{*}v") or ""
                continue
            if formula.attrib:
                return data
            expressions[addr] = formula.text or ""
            targets[addr] = cell
        for addr in office_checks.calculation_order(expressions):
            cell = targets[addr]
            expr = expressions[addr]
            v = cell.find("{*}v")
            if v is None:
                v = etree.SubElement(cell, cell.tag[:-1] + "v")
            if not v.text:
                v.text = str(office_checks.evaluate(expr, known))
                changed = True
            known[addr] = v.text
        updates = {path: etree.tostring(root, encoding="utf-8")} if changed else {}
        name, values, _ = office_checks.sheet_values({**parts, **updates})
        for k, raw in parts.items():
            if k.startswith("xl/charts/chart") and k.endswith(".xml"):
                filled = chart_caches(raw, name, values)
                if filled != raw:
                    updates[k] = filled
        if not updates:
            return data
        office_checks.check_sheet({**parts, **updates})
    except (DecimalException, KeyError, ValueError):
        return data
    return document_properties.replace_parts(data, updates)
