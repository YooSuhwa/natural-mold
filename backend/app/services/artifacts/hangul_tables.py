"""Map the renderer's table geometry back to the exact XML paragraphs in section zero."""

from collections import defaultdict
from xml.etree.ElementTree import Element, tostring

from defusedxml import ElementTree

DIRECTIONS = ("LEFT", "CENTER", "RIGHT")


def locations(root: Element, pages: list[dict]) -> dict[int, int]:
    by_paragraph = defaultdict(list)
    for page in pages:
        by_paragraph[page["paragraph"]].append(page)
    result = {}
    number = 0
    for i, p in enumerate(root.findall("{*}p")):
        tables = p.findall(".//{*}tbl")
        number += len(tables)
        if len(tables) != 1 or len(by_paragraph[i]) != 1:
            continue
        table = tables[0]
        page = by_paragraph[i][0]
        if (
            table.get("rowCnt") == str(page["rows"])
            and table.get("colCnt") == str(page["columns"])
            and type(page["page"]) is int
            and 1 <= page["page"] <= 50
        ):
            result[number] = page["page"]
    return result


def styles(header: bytes) -> dict[str, tuple[str, dict[str, str]]]:
    groups: dict[bytes, dict[str, str]] = defaultdict(dict)
    found = {}
    for p in ElementTree.fromstring(header).findall(".//{*}paraPr"):
        a = p.find("{*}align")
        if a is None or a.get("horizontal") not in DIRECTIONS:
            continue
        key = p.attrib.pop("id")
        direction = a.attrib.pop("horizontal")
        p.tail = None
        if not key.isascii() or not key.isdecimal() or key in found:
            return {}
        group = groups[tostring(p)]
        group.setdefault(direction, key)
        found[key] = (direction, group)
    return found


def paragraphs(table: Element) -> list[Element]:
    return [p for row in table.findall("{*}tr")[1:] for p in row.findall(".//{*}p")]


def alignment(table: Element, lookup: dict[str, tuple[str, dict[str, str]]]):
    keys = {p.get("paraPrIDRef", "") for p in paragraphs(table)}
    if not keys or not keys.issubset(lookup):
        return None
    current = {lookup[k][0] for k in keys}
    if len(current) != 1:
        return None
    options = [d for d in DIRECTIONS if all(d in lookup[k][1] for k in keys)]
    if len(options) < 2:
        return None
    return current.pop(), options


def patch(root: Element, header: bytes, change: dict) -> dict[str, str]:
    tbl = root.findall(".//{*}tbl")[change["table"] - 1]
    lookup = styles(header)
    available = alignment(tbl, lookup)
    if not available or available[0] != change["before"] or change["after"] not in available[1]:
        raise ValueError("Cannot change this table alignment")
    mapping = {}
    for p in paragraphs(tbl):
        ref = p.attrib["paraPrIDRef"]
        mapping[ref] = lookup[ref][1][change["after"]]
        p.set("paraPrIDRef", mapping[ref])
    return mapping
