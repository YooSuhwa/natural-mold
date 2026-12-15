"""Bound single-line PowerPoint edits without changing boxes or applying font shrinkage."""

from xml.etree.ElementTree import Element

from defusedxml import ElementTree


class SlideTextOverflow(ValueError):
    pass


def _bounds(shape: Element) -> tuple[int, int, int, int]:
    transform = shape.find("{*}spPr/{*}xfrm")
    if transform is None:
        transform = shape.find("{*}xfrm")
    if transform is None or transform.get("rot", "0") != "0":
        raise SlideTextOverflow
    offset, size = transform.find("{*}off"), transform.find("{*}ext")
    if offset is None or size is None:
        raise SlideTextOverflow
    x, y = int(offset.attrib["x"]), int(offset.attrib["y"])
    w, h = int(size.attrib["cx"]), int(size.attrib["cy"])
    if w < 0 or h < 0:
        raise SlideTextOverflow
    return x, y, x + w, y + h


def check_growth(presentation: bytes, slide: Element, text: Element, after: str) -> None:
    tree = slide.find("{*}cSld/{*}spTree")
    size = ElementTree.fromstring(presentation).find("{*}sldSz")
    if tree is None or size is None:
        raise SlideTextOverflow
    target = next(
        (sp for sp in tree.findall("{*}sp") if sp.find("{*}txBody/{*}p/{*}r/{*}t") is text),
        None,
    )
    if target is None:
        raise SlideTextOverflow
    body = target.find("{*}txBody")
    if body is None:
        raise SlideTextOverflow
    layout = body.find("{*}bodyPr")
    run = body.find("{*}p/{*}r/{*}rPr")
    paragraph = body.find("{*}p/{*}pPr")
    if (
        layout is None
        or layout.get("wrap") != "none"
        or layout.get("rot", "0") != "0"
        or layout.get("vert", "horz") != "horz"
        or layout.find("{*}spAutoFit") is None
        or paragraph is None
        or paragraph.get("algn") != "l"
        or any(paragraph.get(k, "0") != "0" for k in ("marL", "marR", "indent", "rtl"))
        or paragraph.find("{*}buChar") is not None
        or paragraph.find("{*}buAutoNum") is not None
        or len(body.findall("{*}p")) != 1
        or len(body.findall(".//{*}t")) != 1
        or body.find(".//{*}br") is not None
        or run is None
        or run.get("spc", "0") != "0"
        or not after.strip()
        or not after.isprintable()
    ):
        raise SlideTextOverflow
    em = 127 * int(run.get("sz", "0"))
    x, y, _, bottom = _bounds(target)
    width, height = int(size.attrib["cx"]), int(size.attrib["cy"])
    left, right = int(layout.get("lIns", "91440")), int(layout.get("rIns", "91440"))
    vertical = int(layout.get("tIns", "45720")) + int(layout.get("bIns", "45720"))
    if (
        min(x, y, left, right, vertical) < 0
        or em <= 0
        or bottom - y - vertical < em
        or bottom > height
    ):
        raise SlideTextOverflow
    end = x + left + right + (len(after) * em * 6 + 4) // 5
    if end > width:
        raise SlideTextOverflow
    for other in tree:
        if other is target or other.tag.split("}")[-1] in {"nvGrpSpPr", "grpSpPr"}:
            continue
        x1, y1, x2, y2 = _bounds(other)
        if x1 < end and x2 > x and y1 < bottom and y2 > y:
            raise SlideTextOverflow
