"""Validate only the plain text slides generated from the fixed Office template."""

import io
import re
from zipfile import ZIP_DEFLATED, ZipFile

from defusedxml import ElementTree

from app.services.artifacts import office_checks, office_fields

UNIT = 9525
BOX = re.compile(
    rb'<p:spPr><a:xfrm><a:off x="-?\d+" y="-?\d+"/><a:ext cx="\d+" cy="\d+"/></a:xfrm>'
)


def position(index: int) -> dict[str, int]:
    return {"x": 60, "y": 45 + 73 * index, "w": 830, "h": 65}


def expected_box(index: int) -> bytes:
    box = position(index)
    return (
        f'<p:spPr><a:xfrm><a:off x="{box["x"] * UNIT}" y="{box["y"] * UNIT}"/>'
        f'<a:ext cx="{box["w"] * UNIT}" cy="{box["h"] * UNIT}"/></a:xfrm>'
    ).encode()


def corrections(parts: dict[str, bytes], pages: list[list[str]]) -> dict[str, bytes]:
    root = ElementTree.fromstring(parts["ppt/presentation.xml"])
    size = root.find("{*}sldSz")
    if size is None or (size.get("cx"), size.get("cy")) != ("12192000", "6858000"):
        raise ValueError("Unexpected page size")
    try:
        order = office_fields.slides(parts, "pptx")
    except KeyError as exc:
        raise ValueError("Missing slide relationship") from exc
    if len(order) != len(pages) or len(root.findall("{*}sldIdLst/{*}sldId")) != len(pages):
        raise ValueError("Slide count mismatch")
    changes = {}
    for path, lines in zip(order, pages, strict=True):
        raw = parts[path]
        slide = ElementTree.fromstring(raw)
        tree = slide.find("{*}cSld/{*}spTree")
        if tree is None or [node.tag.split("}")[-1] for node in tree] != [
            "nvGrpSpPr",
            "grpSpPr",
            *(["sp"] * len(lines)),
        ]:
            raise ValueError("Unexpected slide elements")
        shapes = tree.findall("{*}sp")
        if [t.text for t in slide.findall(".//{*}t")] != lines or any(
            [t.text for t in shape.findall(".//{*}t")] != [line]
            for shape, line in zip(shapes, lines, strict=True)
        ):
            raise ValueError("Slide content mismatch")
        expected = [expected_box(i) for i in range(len(lines))]
        matches = True
        for index, shape in enumerate(shapes):
            transform = shape.find("{*}spPr/{*}xfrm")
            if transform is None or transform.attrib or len(transform) != 2:
                raise ValueError("Unsupported slide transform")
            offset = transform.find("{*}off")
            extent = transform.find("{*}ext")
            box = position(index)
            if offset is None or extent is None:
                raise ValueError("Missing slide coordinates")
            if offset.attrib != {
                "x": str(box["x"] * UNIT),
                "y": str(box["y"] * UNIT),
            } or extent.attrib != {"cx": str(box["w"] * UNIT), "cy": str(box["h"] * UNIT)}:
                matches = False
        if matches:
            continue
        if len(BOX.findall(raw)) != len(lines):
            raise ValueError("Unsupported slide layout")
        boxes = iter(expected)
        fixed = BOX.sub(lambda _, boxes=boxes: next(boxes), raw)
        if fixed == raw:
            raise ValueError("Ambiguous slide layout")
        changes[path] = fixed
    return changes


def restore(data: bytes, pages: list[list[str]]) -> bytes:
    parts = office_checks.check_office(data, "pptx")
    changes = corrections(parts, pages)
    if not changes:
        return data
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for path, raw in parts.items():
            archive.writestr(path, changes.get(path, raw))
    return output.getvalue()
