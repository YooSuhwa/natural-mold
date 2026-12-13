import posixpath
import re
import zipfile
from decimal import InvalidOperation
from xml.etree.ElementTree import Element, SubElement, tostring

from defusedxml import ElementTree

from app.services.artifacts import office_checks

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
BOOK = office_checks.MAIN["xlsx"]
LINKS = "xl/_rels/workbook.xml.rels"


def _path(link: Element) -> str:
    return posixpath.normpath(posixpath.join("xl", link.attrib["Target"])).lstrip("/")


def _expand_strings(parts: dict[str, bytes], sheet: Element, links: list[Element]):
    shared = [cell for cell in sheet.findall(".//{*}c") if cell.get("t") == "s"]
    if not shared:
        return
    paths = [_path(link) for link in links if link.get("Type") == REL + "/sharedStrings"]
    if paths != ["xl/sharedStrings.xml"] or len(shared) > 10000:
        raise ValueError("Unknown string table")
    entries = ElementTree.fromstring(parts[paths[0]]).findall("{*}si")
    budget = 4 * 1024**2
    for cell in shared:
        index = cell.findtext("{*}v") or ""
        if not re.fullmatch(r"[0-9]{1,6}", index) or int(index) >= len(entries):
            raise ValueError("Missing text")
        text = entries[int(index)].findall("{*}t")
        if len(text) != 1 or cell.find(".//{*}t") is not None or cell.find("{*}f") is not None:
            raise ValueError("Unsupported shared string")
        value = text[0].text or ""
        budget -= len(value)
        if budget < 0:
            raise ValueError("Sheet too large")
        cell.set("t", "inlineStr")
        SubElement(cell, "t").text = value


def _select(parts: dict[str, bytes], name: str | None) -> dict[str, bytes]:
    sheets = ElementTree.fromstring(parts[BOOK]).findall(".//{*}sheet")
    if not 1 <= len(sheets) <= 100 or (name is None and len(sheets) != 1):
        raise ValueError("Select one sheet")
    names = [s.attrib["name"] for s in sheets]
    if len({n.casefold() for n in names}) != len(names):
        raise ValueError("Duplicate sheet")
    if name is not None and name not in names:
        raise ValueError("Unknown sheet")
    selected = sheets[0] if name is None else sheets[names.index(name)]
    if selected.get("state", "visible") != "visible":
        raise ValueError("Hidden sheet")
    if LINKS not in parts and len(sheets) == 1 and not selected.get(f"{{{REL}}}id"):
        return parts
    links = list(ElementTree.fromstring(parts[LINKS]))
    refs = {link.attrib["Id"]: link for link in links}
    if len(refs) != len(links):
        raise ValueError("Duplicate link")
    paths = []
    for tab in sheets:
        link = refs[tab.attrib[f"{{{REL}}}id"]]
        path = _path(link)
        if (
            link.get("Type") != REL + "/worksheet"
            or not re.fullmatch(r"xl/worksheets/sheet[0-9]+\.xml", path)
            or path in paths
        ):
            raise ValueError("Ambiguous worksheet")
        paths.append(path)
    if len(sheets) > 1 and any(n.startswith("xl/charts/") for n in parts):
        raise ValueError("Unsupported charts")
    sheet = ElementTree.fromstring(parts[paths[sheets.index(selected)]])
    if any(n.get("hidden") in ("true", "1") for n in sheet.iter()):
        raise ValueError("Hidden cells")
    _expand_strings(parts, sheet, links)
    book = Element("workbook")
    book.append(selected)
    return {**parts, BOOK: tostring(book), "xl/worksheets/sheet1.xml": tostring(sheet)}


def values(data: bytes, name: str | None) -> dict[str, str]:
    try:
        parts = _select(office_checks.read_package(data), name)
        office_checks.check_sheet(parts)
        return office_checks.sheet_values(parts)[1]
    except (
        InvalidOperation,
        KeyError,
        ElementTree.ParseError,
        zipfile.BadZipFile,
        RuntimeError,
        OverflowError,
        OSError,
    ) as exc:
        raise ValueError("Invalid workbook") from exc
