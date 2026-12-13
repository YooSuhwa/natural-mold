"""Target only a unique PNG shape. Duplicate shared media before redirecting one relationship."""

import base64
import hashlib
import io
import posixpath
import re
from collections import Counter
from xml.etree.ElementTree import tostring

from defusedxml import ElementTree
from PIL import Image

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
LIMIT = 512 * 1024


def preview(raw: bytes):
    if len(raw) > LIMIT:
        raise ValueError
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as img:
            size = img.size
            if getattr(img, "is_animated", False) or size[0] * size[1] > 4_000_000:
                raise ValueError
            img.verify()
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as img:
            if img.getexif().get(274, 1) != 1:
                raise ValueError
            img.thumbnail((120, 80))
            output = io.BytesIO()
            img.convert("RGBA").save(output, "PNG")
        return size, base64.b64encode(output.getvalue()).decode()
    except (OSError, Image.DecompressionBombError, SyntaxError, RuntimeError) as e:
        raise ValueError("Invalid picture") from e


def targets(parts: dict[str, bytes], slides: list[str]):
    paths = {}
    refs: Counter[str] = Counter()
    for name, raw in parts.items():
        if not name.endswith(".rels"):
            continue
        for entry in ElementTree.fromstring(raw):
            location = posixpath.normpath(
                posixpath.join(posixpath.dirname(posixpath.dirname(name)), entry.attrib["Target"])
            ).lstrip("/")
            refs[location] += 1
            key = (name, entry.get("Id"))
            if key in paths:
                return
            paths[key] = location if entry.get("Type") == REL + "/image" else ""
    png_default = any(
        node.get("Extension", "").lower() == "png" and node.get("ContentType") == "image/png"
        for node in ElementTree.fromstring(parts["[Content_Types].xml"]).findall("{*}Default")
    )
    total = 0
    for slide, path in enumerate(slides, 1):
        root = ElementTree.fromstring(parts[path])
        relfile = "ppt/slides/_rels/" + posixpath.basename(path) + ".rels"
        uses = Counter(
            v
            for node in root.iter()
            for k, v in node.attrib.items()
            if k.startswith("{" + REL + "}")
        )
        ids = Counter(el.get("id") for el in root.findall(".//{*}cNvPr"))
        for pic in root.findall(".//{*}pic"):
            desc = pic.find("{*}nvPicPr/{*}cNvPr")
            blip = pic.find("{*}blipFill/{*}blip")
            if (
                desc is None
                or blip is None
                or len(blip)
                or not re.fullmatch("[1-9][0-9]{0,8}", desc.get("id", ""))
            ):
                continue
            key = blip.get("{" + REL + "}embed")
            name = paths.get((relfile, key), "")
            if not (
                key is not None
                and uses[key] == 1
                and ids[desc.get("id")] == 1
                and (refs[name] == 1 or png_default)
                and re.fullmatch(r"ppt/media/[\w.-]+\.png", name)
            ):
                continue
            raw = parts[name]
            total += len(raw)
            if total > 4 * 1024**2:
                return
            try:
                (width, height), thumbnail = preview(raw)
            except ValueError:
                continue
            yield (
                (name, relfile, key, refs[name]),
                {
                    "kind": "picture",
                    "slide": slide,
                    "shape": int(desc.attrib["id"]),
                    "value": hashlib.sha256(raw).hexdigest(),
                    "width": width,
                    "height": height,
                    "thumbnail": thumbnail,
                },
            )


def replace(parts, slides, changes):
    allowed = {(f["slide"], f["shape"]): (path, f) for path, f in targets(parts, slides)}
    for change in changes:
        (path, relfile, key, count), item = allowed.pop((change["slide"], change["shape"]))
        data = base64.b64decode(change["png"], validate=True)
        if (
            item["value"] != change["before"]
            or hashlib.sha256(data).hexdigest() != change["after"]
            or preview(data)[0] != (item["width"], item["height"])
        ):
            raise ValueError("Picture mismatch")
        if count > 1:
            path = "ppt/media/replacement-" + change["after"] + ".png"
            if path in parts:
                raise ValueError("Media name in use")
            root = ElementTree.fromstring(parts[relfile])
            (rel,) = (entry for entry in root if entry.get("Id") == key)
            rel.set("Target", "../media/" + posixpath.basename(path))
            parts[relfile] = tostring(root, encoding="utf-8", xml_declaration=True)
        parts[path] = data
