"""Validate the text and column chart slides generated from the fixed Office template."""

import io
import re
from zipfile import ZIP_DEFLATED, ZipFile

from defusedxml import ElementTree

from app.services.artifacts import office_checks, office_fields, slide_charts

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


def corrections(
    parts: dict[str, bytes], pages: list[tuple[list[str], slide_charts.SlideChart | None]]
) -> dict[str, bytes]:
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
    chart_count = 0
    for path, (lines, chart) in zip(order, pages, strict=True):
        raw = parts[path]
        slide = ElementTree.fromstring(raw)
        tree = slide.find("{*}cSld/{*}spTree")
        if tree is None or [node.tag.split("}")[-1] for node in tree] != [
            "nvGrpSpPr",
            "grpSpPr",
            *(["sp"] * len(lines)),
            *(["graphicFrame"] if chart else []),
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
        if chart:
            chart_count += 1
            frame = slide_charts.one(tree, "graphicFrame")
            slide_charts.verify(parts, path, frame, chart_count, chart)
            spec = chart.spec()
            coords = (
                f'<p:xfrm><a:off x="{spec["x"] * UNIT}" y="{spec["y"] * UNIT}"/>'
                f'<a:ext cx="{spec["w"] * UNIT}" cy="{spec["h"] * UNIT}"/></p:xfrm>'
            ).encode()
            frames = slide_charts.BOX.findall(raw)
            if len(frames) != 1 or len(slide_charts.one(frame, "xfrm")) != 2:
                raise ValueError("Unsupported chart position")
            if frames[0] != coords:
                raw = slide_charts.BOX.sub(coords, raw)
                changes[path] = raw
        if matches:
            continue
        if len(BOX.findall(raw)) != len(lines):
            raise ValueError("Unsupported slide layout")
        boxes = iter(expected)
        fixed = BOX.sub(lambda _, boxes=boxes: next(boxes), raw)
        if fixed == raw:
            raise ValueError("Ambiguous slide layout")
        changes[path] = fixed
    for prefix, ending in [("ppt/charts/", ".xml"), ("ppt/embeddings/", ".xlsx")]:
        if sum(k.startswith(prefix) and k.endswith(ending) for k in parts) != chart_count:
            raise ValueError("Unexpected chart count")
    return changes


def restore(data: bytes, pages: list[tuple[list[str], slide_charts.SlideChart | None]]) -> bytes:
    parts = office_checks.check_office(data, "pptx")
    changes = corrections(parts, pages)
    if not changes:
        return data
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for path, raw in parts.items():
            archive.writestr(path, changes.get(path, raw))
    return output.getvalue()
