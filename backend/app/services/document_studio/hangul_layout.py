"""Supply missing line metrics on newly authored HWPX pages before rendering."""

import io
import zipfile

from defusedxml import ElementTree
from lxml import etree

from app.services.artifacts import document_properties, hangul


def _amount(node, key):
    value = node.get(key, "") if node is not None else ""
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 6 else 0


def _reserve(p, width: int, height: int, spacing: int = 0, *, top: int = 0):
    if not width or not height or p.find("./{*}linesegarray") is not None:
        return False
    ns = etree.QName(p).namespace
    if not ns:
        return False
    lines = etree.SubElement(p, f"{{{ns}}}linesegarray")
    etree.SubElement(
        lines,
        f"{{{ns}}}lineseg",
        textpos="0",
        vertpos=str(top),
        vertsize=str(height),
        textheight=str(height),
        baseline=str(height * 85 // 100),
        spacing=str(spacing),
        horzpos="0",
        horzsize=str(width),
        flags="393216",
    )
    return True


def _fit_wrapped_row(row, fonts: dict[str, int]) -> int:
    cells = row.findall("./{*}tc")
    sizes = row.findall("./{*}tc/{*}cellSz")
    heights = {_amount(node, "height") for node in sizes}
    if len(heights) != 1 or not cells or len(sizes) != len(cells):
        return 0
    old = height = heights.pop()
    for cell in cells:
        if _amount(cell.find("./{*}cellSpan"), "rowSpan") != 1:
            return 0
        parts = cell.findall("./{*}subList/{*}p")
        if len(parts) != 1:
            continue
        p = parts[0]
        breaks = p.findall("./{*}run/{*}t/{*}lineBreak")
        if not breaks or p.find("./{*}linesegarray") is not None:
            continue
        margin = cell.find("./{*}cellMargin")
        size = max(fonts.get(run.get("charPrIDRef"), 0) for run in p.findall("./{*}run"))
        padding = _amount(margin, "top") + _amount(margin, "bottom")
        height = max(height, padding + (len(breaks) + 1) * size * 3 // 2)
    if not 0 < old < height <= 84000:
        return 0
    for size_node in sizes:
        size_node.set("height", str(height))
    return height - old


def _table(table, fonts: dict[str, int]):
    changed = False
    size = table.find("./{*}sz")
    height = _amount(size, "height")
    if not height or size is None:
        return False
    caption = table.findall("./{*}caption[@side='TOP']/{*}subList/{*}p")
    if len(caption) == 1:
        p = caption[0]
        runs = p.findall("./{*}run")
        texts = p.findall("./{*}run/{*}t")
        if (
            runs
            and len(texts) == len(runs)
            and all(len(run) == 1 for run in runs)
            and all(hangul.plain_text(text) for text in texts)
        ):
            font = max(fonts.get(run.get("charPrIDRef"), 0) for run in runs)
            width = _amount(size, "width")
            if (len("".join(p.itertext())) + len(p.findall(".//{*}nbSpace"))) * font <= width:
                changed = _reserve(p, width, font, font * 3 // 10)
                margin = table.find("./{*}outMargin")
                if changed and margin is not None and margin.get("bottom") == "0":
                    margin.set("bottom", str(font // 2))
    for cell in table.findall("./{*}tr/{*}tc/{*}subList[@vertAlign='TOP']"):
        if len(cell.findall("./{*}p")) > 1 and cell.find("./{*}p/{*}linesegarray") is None:
            cell.set("vertAlign", "CENTER")
            changed = True
    growth = sum(_fit_wrapped_row(row, fonts) for row in table.findall("./{*}tr"))
    if growth:
        size.set("height", str(height + growth))
    return changed or bool(growth)


def _diagram(shape, fonts: dict[str, int], *, legacy: bool) -> bool:
    """An icon with a line box hides the following unmeasured shape label in rhwp."""
    box = shape.find("./{*}drawText/{*}subList[@vertAlign='CENTER']")
    if box is None or len(box) != 2:
        return False
    icon, label = box
    pic = icon.find("./{*}run/{*}pic")
    texts = label.findall("./{*}run/{*}t")
    if (
        pic is None
        or pic.find("./{*}pos[@treatAsChar='1']") is None
        or len(icon.findall("./{*}run")) != 1
        or any(t.text or len(t) for t in icon.findall("./{*}run/{*}t"))
        or not texts
        or label.find("./{*}linesegarray") is not None
        or any(len(run) != 1 for run in label)
        or len(texts) != len(label)
        or not all(hangul.plain_text(t) for t in texts)
    ):
        return False
    size = pic.find("./{*}sz")
    w, h = _amount(size, "width"), _amount(size, "height")
    outer = shape.find("./{*}curSz")
    margin = shape.find("./{*}drawText/{*}textMargin")
    width = _amount(outer, "width") - _amount(margin, "left") - _amount(margin, "right")
    height = _amount(outer, "height") - _amount(margin, "top") - _amount(margin, "bottom")
    font = max(fonts.get(run.get("charPrIDRef"), 0) for run in label)
    gap = min(font // 2, height - h - font)
    length = len("".join(label.itertext())) + len(label.findall(".//{*}nbSpace"))
    if not (0 < w <= width and h and gap >= 0 and 0 < length * font <= width):
        return False
    if legacy:
        row = icon.find("./{*}linesegarray/{*}lineseg")
        if row is None or row.get("flags") != "393216" or row.get("vertpos") != "0":
            return False
        if _amount(row, "vertsize") != h or _amount(row, "horzsize") != w:
            return False
    elif not _reserve(icon, w, h):
        return False
    return _reserve(label, width, font, top=h + gap)


def _fonts(header):
    return {
        n.get("id", ""): _amount(n, "height")
        for n in ElementTree.fromstring(header).findall(".//{*}charPr")
    }


def print_source(data: bytes) -> bytes:
    """Supply missing label metrics on a temporary copy of early Studio exports."""
    original, parts = hangul.section(data)
    header = parts.get("Contents/header.xml")
    version = parts.get("version.xml")
    if not header or not version or original.find(".//{*}polygon") is None:
        return data
    if ElementTree.fromstring(version).get("application") != document_properties.APPLICATION:
        return data
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = etree.fromstring(
            archive.read(hangul.SECTION), etree.XMLParser(resolve_entities=False, no_network=True)
        )
    fonts = _fonts(header)
    changed = False
    for shape in xml.findall(".//{*}polygon"):
        changed = _diagram(shape, fonts, legacy=True) or changed
    if not changed:
        return data
    rendered = etree.tostring(xml, encoding="UTF-8", xml_declaration=True, standalone=True)
    return document_properties.replace_parts(data, {hangul.SECTION: rendered})


def fit(root, header: bytes | None) -> bool:
    if not header:
        return False
    fonts = _fonts(header)
    changed = False
    for shape in root.findall(".//{*}polygon"):
        changed = _diagram(shape, fonts, legacy=False) or changed
    paragraphs = root.findall("./{*}p") + root.findall(
        "./{*}p/{*}run/{*}tbl/{*}tr/{*}tc/{*}subList/{*}p"
    )
    for p in paragraphs:
        runs = p.findall("./{*}run")
        if len(runs) != 1 or p.find("./{*}linesegarray") is not None:
            continue
        controls = [
            e
            for e in runs[0]
            if isinstance(e.tag, str) and not (e.tag.endswith("}t") and not len(e) and not e.text)
        ]
        if len(controls) != 1 or controls[0].find("./{*}pos[@treatAsChar='1']") is None:
            continue
        obj = controls[0]
        if obj.tag.endswith("}pic"):
            size = obj.find("./{*}sz")
            changed = _reserve(p, _amount(size, "width"), _amount(size, "height")) or changed
        elif obj.tag.endswith("}tbl") and p.getparent() is root:
            changed = _table(obj, fonts) or changed
    return changed
