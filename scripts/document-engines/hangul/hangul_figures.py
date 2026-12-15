"""Match rendered diagram geometry and embedded image references to their HWPX sources."""

import hashlib
import math
import re
from collections import Counter

from lxml import etree

_MIN_COLUMN_HEIGHT = round(0.4 * 7200 / 25.4)


def _xml(archive, name):
    return etree.fromstring(
        archive.read(name), etree.XMLParser(resolve_entities=False, no_network=True)
    )


def match_pictures(archive, root, pictures):
    names = archive.namelist()
    assets = {n for n in names if n.startswith("BinData/") and not n.endswith("/")}
    images = root.findall(".//{*}pic")
    if len(set(names)) != len(names):
        raise ValueError("Ambiguous package")
    if not images and not pictures and not assets:
        return
    if "Contents/content.hpf" not in names:
        if len(images) != len(pictures) or sorted(map(archive.read, assets)) != sorted(pictures):
            raise ValueError("Lost image")
        return

    mapping = {}
    for item in _xml(archive, "Contents/content.hpf").findall(".//{*}item"):
        path = item.get("href", "")
        if path not in assets:
            continue
        key = item.get("id")
        if not key or key in mapping or ".." in path.split("/") or "\\" in path:
            raise ValueError("Ambiguous image")
        mapping[key] = path
    refs = []
    for picture in images:
        bits = picture.findall(".//{*}img")
        if len(bits) != 1:
            raise ValueError("Missing image reference")
        refs.append(bits[0].get("binaryItemIDRef"))
    if "Contents/header.xml" in names:
        fills = {}
        for fill in _xml(archive, "Contents/header.xml").findall(".//{*}borderFill"):
            bits = fill.findall(".//{*}img")
            if bits:
                key = fill.get("id")
                if not key or key in fills or len(bits) != 1:
                    raise ValueError("Ambiguous background image")
                fills[key] = bits[0].get("binaryItemIDRef")
        for cell in root.findall(".//{*}tc"):
            key = cell.get("borderFillIDRef")
            if key in fills:
                refs.append(fills[key])
    if len(refs) != len(pictures) or any(ref not in mapping for ref in refs):
        raise ValueError("Missing image")
    if {mapping[ref] for ref in refs} != assets:
        raise ValueError("Unverified image")
    digests = {name: hashlib.sha256(archive.read(name)).digest() for name in assets}
    if Counter(digests[mapping[ref]] for ref in refs) != Counter(
        hashlib.sha256(blob).digest() for blob in pictures
    ):
        raise ValueError("Changed image")


def _path(points, color):
    if not 4 <= len(points) <= 128 or points[0] != points[-1]:
        raise ValueError("Unclosed figure")
    x, y = points[0]
    return "polygon", color, tuple((round(a - x), round(b - y)) for a, b in points)


def rendered_geometry(root, width, height):
    """Record solid shapes in HWP units. One CSS pixel at 96 dpi is 75 units."""
    seen = Counter()
    for node in root.iter():
        kind = etree.QName(node).localname
        color = node.get("fill", "").lower()
        if kind == "path":
            data = node.get("d", "")
            number = r"[0-9]{1,4}(?:\.[0-9]{1,20})?"
            if len(data) > 8192 or not re.fullmatch(
                rf"M{number} {number}(?: L{number} {number}){{3,127}} Z", data
            ):
                raise ValueError("Unsupported path")
            points = []
            for pair in data[:-2].split(" L"):
                x, y = map(float, pair.removeprefix("M").split())
                if not (0 <= x <= width and 0 <= y <= height):
                    raise ValueError("Clipped diagram")
                points.append((75 * x, 75 * y))
            seen[_path(points, color)] += 1
        if kind == "ellipse":
            cx, cy, rx, ry = (float(node.attrib[k]) for k in ("cx", "cy", "rx", "ry"))
            if not (0 < rx <= cx <= width - rx and 0 < ry <= cy <= height - ry):
                raise ValueError("Clipped marker")
            seen["ellipse", color, round(150 * rx), round(150 * ry)] += 1
        if kind == "rect" and color.startswith("#"):
            w, h = (float(node.get(k, "0")) for k in ("width", "height"))
            seen["rect", color, round(75 * w), round(75 * h)] += 1
        if kind == "line":
            x1, x2, y1, y2 = (float(node.get(k, "0")) for k in ("x1", "x2", "y1", "y2"))
            seen[
                "line",
                node.get("stroke", "").lower(),
                round(75 * abs(x1 - x2)),
                round(75 * abs(y1 - y2)),
            ] += 1
    return seen


def _pair(element, child, fields):
    node = element.find("{*}" + child)
    if node is None:
        raise ValueError("Missing geometry")
    return tuple(int(node.attrib[field]) for field in fields)


def verify_geometry(root, seen):
    required = Counter()
    for tag in ("polygon", "ellipse", "rect"):
        for node in root.findall(".//{*}" + tag):
            paint = node.find("./{*}fillBrush/{*}winBrush")
            if paint is None and tag == "rect" and node.find("{*}drawText") is not None:
                continue
            if paint is None:
                raise ValueError("Unknown paint")
            color = paint.get("faceColor", "").lower()
            if tag == "polygon":
                points = [(int(n.attrib["x"]), int(n.attrib["y"])) for n in node.findall("{*}pt")]
                required[_path(points, color)] += 1
            else:
                required[tag, color, *_pair(node, "curSz", ("width", "height"))] += 1
    for node in root.findall(".//{*}line"):
        stroke = node.find("{*}lineShape")
        if stroke is None or node.getparent().tag.split("}")[-1] != "container":
            raise ValueError("Unsupported line")
        x, y = _pair(node, "startPt", ("x", "y"))
        a, b = _pair(node, "endPt", ("x", "y"))
        required["line", stroke.get("color", "").lower(), abs(x - a), abs(y - b)] += 1
    if required - seen or any(k[0] in ("polygon", "ellipse") for k in seen - required):
        raise ValueError("Figure mismatch")


def text(node):
    return "".join("".join("".join(t.itertext()).split()) for t in node.findall(".//{*}t"))


def match_pages(root, pages):
    """Floating groups outside cells are painted after the main text of each page."""
    projected = []
    body, floating = [], []
    for paragraph in root:
        if paragraph.get("pageBreak") == "1" and (body or floating):
            projected.append("".join(body + floating))
            body, floating = [], []
        if paragraph.find("./{*}run/{*}container") is not None:
            floating.append(text(paragraph))
        else:
            body.append(text(paragraph))
    projected.append("".join(body + floating))
    if not any(projected) or projected != pages:
        raise ValueError("Lost text or changed page")


def _check_table(root, labels, values, unit, required):
    percent = values[0].endswith("%")
    scale = 10000 if unit in {"(단위:만원)", "단위:만원"} else 1
    if len(set(labels)) != len(labels) or any(v.endswith("%") != percent for v in values):
        raise ValueError("Ambiguous chart")
    candidates = []
    for table in root.findall(".//{*}tbl"):
        rows = {}
        for row in table.findall("{*}tr")[1:]:
            cells = row.findall("{*}tc")
            if cells and (key := text(cells[0])) in labels:
                if key in rows:
                    break
                rows[key] = [text(cell) for cell in cells[1:]]
        else:
            if len(rows) != len(labels):
                continue
            columns = zip(*(rows[label] for label in labels), strict=False)
            for column in columns:
                if required:
                    if column != tuple(values):
                        raise ValueError("Stale chart")
                    return
                if all(
                    v.endswith("%") == percent and re.fullmatch(r"[0-9][0-9,]*(?:\.[0-9]+)?%?", v)
                    for v in column
                ):
                    candidates.append(column)
    if required:
        raise ValueError("Stale chart")
    if not candidates:
        return

    def agrees(raw, displayed):
        target = displayed.rstrip("%").replace(",", "")
        tolerance = 0.5 * 10 ** -len(target.partition(".")[2])
        number = float(raw.rstrip("%").replace(",", "")) / scale
        return math.isfinite(number) and abs(number - float(target)) <= tolerance

    if not any(
        all(agrees(a, b) for a, b in zip(column, values, strict=True)) for column in candidates
    ):
        raise ValueError("Stale chart")


def verify_bars(group, root, *, single):
    """Test grouped bar charts independently of decorative timelines and quadrants."""
    bars = group.findall("{*}rect")
    if group.findall("{*}ellipse"):
        return
    count = len(bars) // 3
    if (
        len(group.findall("{*}line")) != 1
        or not 2 <= count <= 60
        or len(bars) not in (count * 3, count * 3 + 1)
    ):
        raise ValueError("Unsupported chart")
    values = [text(node) for node in bars[count : 2 * count]]
    labels = [text(node) for node in bars[2 * count : 3 * count]]
    if not all(labels) or not all(re.fullmatch(r"[0-9][0-9,]*(?:\.[0-9]+)?%?", s) for s in values):
        raise ValueError("Missing chart value")
    numbers = [float(v.rstrip("%").replace(",", "")) for v in values]
    heights = [_pair(n, "curSz", ("height",))[0] for n in bars[:count]]
    if not all(math.isfinite(n) and n >= 0 for n in numbers) or any(h <= 0 for h in heights):
        raise ValueError("Invalid chart value")
    scale = max(heights) / max(numbers) if any(numbers) else 0
    for height, number in zip(heights, numbers, strict=True):
        if number == 0:
            if height != _MIN_COLUMN_HEIGHT:
                raise ValueError("Invalid zero column")
        elif abs(height - number * scale) > 1.1:
            raise ValueError("Chart size mismatch")
    unit = text(bars[-1]) if len(bars) > 3 * count else ""
    _check_table(
        root,
        labels,
        values,
        unit,
        single and not unit and all(re.fullmatch(r"[0-9][0-9,]*", v) for v in values),
    )
