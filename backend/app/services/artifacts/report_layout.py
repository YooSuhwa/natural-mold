"""Cross-check ordered blocks and embedded media in single-section report conversions."""

import re
from xml.etree.ElementTree import Element

from defusedxml import ElementTree

from app.services.artifacts import hangul

MAX_TABLES = 8
MAX_IMAGES = 8


def text(node: Element) -> str:
    return "".join(hangul.content(t) for t in node.findall(".//{*}t")).replace("\xa0", " ")


def slide_text(slide: Element) -> tuple[str, str | None]:
    chunks = []
    prefix = None
    for node in slide.iter():
        if node.tag.endswith("}chart"):
            if prefix is not None:
                raise ValueError("Multiple charts")
            prefix = "".join(chunks)
        elif node.tag.endswith("}p"):
            bullet = node.find("{*}pPr/{*}buChar")
            if bullet is not None:
                marker = bullet.get("char", "")
                if len(marker) != 1 or not marker.strip():
                    raise ValueError("Invalid list marker")
                chunks.append(marker)
        elif node.tag.endswith("}t"):
            chunks.append(hangul.content(node))
    return "".join(chunks), prefix


def blocks(root: Element):
    body = root.find("{*}body")
    order = []
    for block in root if body is None else body:
        if block.tag.endswith("}sectPr"):
            continue
        tables = [block] if block.tag.split("}")[-1] == "tbl" else block.findall(".//{*}tbl")
        drawings = block.findall(".//{*}drawing" if body is not None else ".//{*}pic")
        if len(tables) + len(drawings) > 1:
            raise ValueError("Nested report element")
        if tables:
            if text(tables[0]) != text(block):
                raise ValueError("Mixed table and text")
            if body is None:
                for r, row in enumerate(tables[0].findall("{*}tr")):
                    for c, cell in enumerate(row.findall("{*}tc")):
                        addr = cell.find("{*}cellAddr")
                        if addr is not None and (addr.get("rowAddr"), addr.get("colAddr")) != (
                            str(r),
                            str(c),
                        ):
                            raise ValueError("Converted content changed at table cell")
            rows = [
                [text(cell) for cell in row.findall("{*}tc")] for row in tables[0].findall("{*}tr")
            ]
            if not rows or not rows[0] or any(len(row) != len(rows[0]) for row in rows):
                raise ValueError("Invalid report table")
            order.append(("table", rows))
        elif drawings:
            if text(block):
                raise ValueError("Mixed picture and text")
            order.append(("picture", None))
        elif value := text(block):
            order.append(("paragraph", value))
    return order


def single(parent: Element, tag: str) -> Element:
    found = parent.findall("{*}" + tag)
    if len(found) != 1:
        raise ValueError("Missing or ambiguous picture element")
    return found[0]


def dimensions(pic: Element) -> tuple[int, int]:
    size = single(pic, "sz")
    w, h = (int(size.attrib[k]) for k in ("width", "height"))
    if not (w > 0 and h > 0 and size.get("widthRelTo") == size.get("heightRelTo") == "ABSOLUTE"):
        raise ValueError("Invalid picture dimensions")
    return w, h


def check_shape(pic: Element):
    width, height = dimensions(pic)
    rect = single(pic, "imgRect")
    corners = [(0, 0), (width, 0), (width, height), (0, height)]
    for i, (x, y) in enumerate(corners):
        point = single(rect, "pt" + str(i))
        if int(point.attrib["x"]) != x or int(point.attrib["y"]) != y:
            raise ValueError("Changed picture position")
    dim = single(pic, "imgDim")
    src_w, src_h = (int(dim.attrib[name]) for name in ("dimwidth", "dimheight"))
    pos = single(pic, "pos")
    if (
        min(src_w, src_h) <= 0
        or pic.get("href")
        or pic.get("reverse", "0") != "0"
        or pos.get("treatAsChar") != "1"
        or single(pic, "rotationInfo").get("angle") != "0"
        or any(single(pic, "flip").get(axis) != "0" for axis in ("horizontal", "vertical"))
        or len(single(pic, "effects"))
    ):
        raise ValueError("Unsupported picture transform")
    if any(
        int(single(pic, "imgClip").attrib[k]) != n
        for k, n in (("left", 0), ("top", 0), ("right", src_w), ("bottom", src_h))
    ):
        raise ValueError("Clipped picture")
    for name in ("transMatrix", "scaMatrix", "rotMatrix"):
        m = single(single(pic, "renderingInfo"), name)
        if [float(m.attrib[f"e{i}"]) for i in range(1, 7)] != [1, 0, 0, 0, 1, 0]:
            raise ValueError("Transformed picture")


def hangul_images(root: Element, parts: dict[str, bytes]) -> list[bytes]:
    pics = root.findall(".//{*}pic")
    files = {k for k in parts if k.lower().startswith("bindata/") and not k.endswith("/")}
    if not pics and not files:
        return []
    if not pics or len(pics) > MAX_IMAGES or "Contents/content.hpf" not in parts:
        raise ValueError("Unsupported picture package")
    manifest = ElementTree.fromstring(parts["Contents/content.hpf"])
    refs = {}
    for item in manifest.findall(".//{*}item"):
        key = item.attrib["id"]
        if key in refs:
            raise ValueError("Duplicate picture reference")
        refs[key] = item
    used = set()
    images = []
    for pic in pics:
        check_shape(pic)
        img = single(pic, "img")
        item = refs.get(img.attrib["binaryItemIDRef"])
        if (
            item is None
            or item.get("isEmbeded") != "1"
            or img.get("effect") != "REAL_PIC"
            or any(img.get(k, "0") != "0" for k in ("alpha", "bright", "contrast"))
        ):
            raise ValueError("Unverified picture")
        name = item.attrib["href"]
        if name not in files or not re.fullmatch(r"BinData/[\w.-]+\.(?:png|jpe?g)", name, re.I):
            raise ValueError("Invalid picture location")
        used.add(name)
        images.append(parts[name])
    if used != files or sum(map(len, images)) > 8 * 1024**2:
        raise ValueError("Unverified picture data")
    return images


def word_image(node: Element, parts: dict[str, bytes]) -> bytes:
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    blips = node.findall(".//{*}blip")
    if len(blips) != 1 or len(blips[0]) or blips[0].get("{" + rel + "}link"):
        raise ValueError("Unsupported picture reference")
    rid = blips[0].get("{" + rel + "}embed")
    if not rid or "word/_rels/document.xml.rels" not in parts:
        raise ValueError("Missing image relationship")
    refs = ElementTree.fromstring(parts["word/_rels/document.xml.rels"])
    matches = [r for r in refs if r.get("Id") == rid]
    if len(matches) != 1 or matches[0].get("Type") != rel + "/image":
        raise ValueError("Invalid image relationship")
    path = matches[0].get("Target", "")
    if (
        not re.fullmatch(r"media/[\w.-]+\.(?:png|jpg|jpeg)", path, re.I)
        or "word/" + path not in parts
    ):
        raise ValueError("Invalid picture location")
    return parts["word/" + path]
