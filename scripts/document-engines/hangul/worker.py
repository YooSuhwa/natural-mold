"""Isolated HWPX builder, HWP importer and targeted editor."""

import base64
import copy
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from lxml import etree

STUDIO = Path("/engine/studio/tools")


def text_value(node):
    value = node.text or ""
    for part in node:
        if not part.tag.endswith(("}nbSpace", "}fwSpace")):
            raise ValueError("Unsupported text")
        value += " " + (part.tail or "")
    return value


def edit_run(p, change, checks):
    texts = p.findall("{*}run/{*}t")
    index = change["run_index"]
    if (
        change.get("role") != "body"
        or len(p) != len(texts)
        or any(len(r) != 1 for r in p)
        or not 0 <= index < len(texts)
    ):
        raise ValueError("Unsupported run")
    node = texts[index]
    old = text_value(node)
    if not old.strip() or old.strip() != change["before"] or not change["after"].strip():
        raise ValueError("Run changed")
    key = change["paragraph"]
    if key not in checks:
        checks[key] = {
            "paragraph": key,
            "page": change["page"],
            "before": "".join(text_value(t) for t in texts),
        }
    if checks[key]["page"] != change["page"]:
        raise ValueError("Page changed")
    new = old.replace(change["before"], change["after"], 1)
    parts = [node.text or "", *(child.tail or "" for child in node)]
    for i in range(len(parts)):
        left = sum(len(s) + 1 for s in parts[:i])
        right = left + len(parts[i]) + len(new) - len(old)
        if right < left:
            continue
        proposed = parts.copy()
        proposed[i] = new[left:right]
        if " ".join(proposed) != new:
            continue
        if i:
            node[i - 1].tail = proposed[i]
        else:
            node.text = proposed[i]
        break
    else:
        raise ValueError("Edit crosses a space control")
    checks[key]["after"] = "".join(text_value(t) for t in texts)


def edit(changes, *, checked=False):
    with (
        zipfile.ZipFile("source.hwpx") as src,
        zipfile.ZipFile("result.hwpx", "w") as dst,
    ):
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        xml = etree.fromstring(src.read("Contents/section0.xml"), parser=parser)
        cells = xml.findall(".//{*}tc")
        prose = [change for change in changes if change.get("kind") == "paragraph"]
        layout = [change for change in prose if change.get("role") in {"caption", "body"}]
        if len(prose) > len(layout):
            Path("check-report").touch()
            Path("report-edits.json").write_text(json.dumps(prose))
        layout = [change for change in layout if "run_index" not in change]
        checks = {}
        for change in changes:
            if change.get("kind") == "alignment":
                table = xml.findall(".//{*}tbl")[change["table"] - 1]
                for row in table.findall("{*}tr")[1:]:
                    for p in row.findall(".//{*}p"):
                        before = p.attrib["paraPrIDRef"]
                        p.set("paraPrIDRef", change["styles"][before])
                continue
            if change.get("kind") == "paragraph":
                p = xml.findall("{*}p")[change["paragraph"]]
                if "run_index" in change:
                    edit_run(p, change, checks)
                    continue
                target = p.findall("{*}run/{*}t")
                if len(p) != 1 or len(p[0]) != 1:
                    raise ValueError("Unsupported paragraph")
            else:
                if "cell_paragraph" in change:
                    cell = cells[change["cell_index"]]
                    if "page" in change:
                        table = cell.getparent().getparent()
                        host = table.getparent().getparent()
                        layout.append(
                            {
                                "paragraph": xml.index(host),
                                "cell": table.findall("{*}tr/{*}tc").index(cell),
                                "part": change["cell_paragraph"],
                                "page": change["page"],
                                "before": change["before"],
                                "after": change["after"],
                            }
                        )
                    p = cell.findall("{*}subList/{*}p")[change["cell_paragraph"]]
                    if len(p) != 1 or len(p[0]) != 1:
                        raise ValueError("Unsupported cell paragraph")
                    target = p.findall("{*}run/{*}t")
                else:
                    target = cells[change["index"]].findall(".//{*}t")
            if len(target) != 1:
                raise ValueError("Incorrect target")
            if text_value(target[0]) != change["before"]:
                raise ValueError("Incorrect target")
            target[0][:] = []
            target[0].text = change["after"]
        layout.extend(checks.values())
        if checked and not layout:
            raise ValueError("Missing layout proof")
        if layout:
            Path("verify-positions.json").write_text(json.dumps(layout))
        for entry in src.infolist():
            if entry.filename.startswith("Preview/"):
                continue
            body = src.read(entry)
            if entry.filename == "Contents/section0.xml":
                body = etree.tostring(xml, encoding="UTF-8", xml_declaration=True)
            dst.writestr(entry, body)


def required_child(parent, path: str):
    node = parent.find(path)
    if node is None:
        raise ValueError("Missing report element")
    return node


def include_centered_style(raw, section, parser):
    header = etree.fromstring(raw, parser=parser)
    properties = required_child(header, ".//{*}paraProperties")
    styles = {p.attrib["id"]: p for p in properties.findall("{*}paraPr")}
    if set(styles) != {str(i) for i in range(len(properties))}:
        raise ValueError("Invalid paragraph styles")
    plan = section.findall(".//{*}tbl")[1]
    ids = {
        p.attrib["paraPrIDRef"] for row in plan.findall("{*}tr")[1:] for p in row.findall(".//{*}p")
    }
    for ref in sorted(ids):
        centered = copy.deepcopy(styles[ref])
        centered.set("id", str(len(properties)))
        required_child(centered, "{*}align").set("horizontal", "CENTER")
        properties.append(centered)
    properties.set("itemCnt", str(len(properties)))
    return etree.tostring(header, encoding="UTF-8", xml_declaration=True)


def reserve_picture_lines(studio=False):
    section = "Contents/section0.xml"
    with zipfile.ZipFile("result.hwpx") as src:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        root = etree.fromstring(src.read(section), parser=parser)
        if studio:
            for caption in root.findall(".//{*}polygon/{*}drawText/{*}subList"):
                caption.set("vertAlign", "TOP")
            bars = required_child(root, ".//{*}container").findall("{*}rect")
            if not bars or len(bars) % 3:
                raise ValueError("Invalid chart geometry")
            count = len(bars) // 3
            for i, box in enumerate(bars[count:]):
                required_child(box, ".//{*}subList").set("vertAlign", "TOP")
                for name in ("orgSz", "curSz"):
                    required_child(box, "{*}" + name).set("height", "1950")
                for name in ("pt2", "pt3"):
                    required_child(box, "{*}" + name).set("y", "1950")
                if i < count:
                    offset = required_child(box, "{*}offset")
                    y = str(max(0, int(offset.get("y", "")) - 640))
                    offset.set("y", y)
                    required_child(box, "{*}renderingInfo/{*}transMatrix").set("e6", y)
        if not studio and root.find(".//{*}pic") is None:
            return
        for paragraph in root.findall("{*}p"):
            pic = paragraph.find("{*}run/{*}pic")
            if pic is None:
                continue
            bounds = pic.find("{*}sz")
            if bounds is None or paragraph.find("{*}linesegarray") is not None:
                raise ValueError("Unexpected picture line")
            height = int(bounds.attrib["height"])
            if not 0 < height <= 720 * 75:
                raise ValueError("Invalid picture height")
            ns = etree.QName(paragraph).namespace
            array = etree.SubElement(paragraph, etree.QName(ns, "linesegarray"))
            size = str(max(height, 1000))
            etree.SubElement(
                array,
                etree.QName(ns, "lineseg"),
                textpos="0",
                vertpos="0",
                vertsize=size,
                textheight=size,
                baseline=size,
                spacing="600",
                horzpos="0",
                horzsize=bounds.attrib["width"] if studio else "42520",
                flags="393216",
            )
        with zipfile.ZipFile("spaced.hwpx", "w") as out:
            for entry in src.infolist():
                body = src.read(entry)
                if studio and entry.filename == "Contents/header.xml":
                    body = include_centered_style(body, root, parser)
                if entry.filename == section:
                    body = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
                out.writestr(entry, body)
    Path("spaced.hwpx").replace("result.hwpx")


def call(*args):
    subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        check=True,
        timeout=30,
    )


def main():
    if not os.getuid() or Path("/sys/class/net/eth0").exists():
        raise RuntimeError("Isolation required")
    job = json.loads(sys.stdin.buffer.read(32 * 1024**2))
    data = base64.b64decode(job["data"], validate=True)
    with tempfile.TemporaryDirectory() as work:
        os.chdir(work)
        action = job["action"]
        if job.get("target") == "pdf" and action == "convert" and job["source"] == "hwpx":
            from hangul_pdf import make_pdf

            Path("source.hwpx").write_bytes(data)
            call("node", "/engine/export-pdf.mjs")
            sys.stdout.buffer.write(make_pdf())
            return
        if job.get("target") == job.get("source") == "pdf" and action in (
            "audit",
            "render",
        ):
            from printed_pages import inspect

            sys.stdout.buffer.write(inspect(data, action == "render"))
            return
        if job.get("target") == "pdf":
            from pdf_fields import process

            sys.stdout.buffer.write(process(job, data))
            return
        if action == "fields" and job.get("source") == job.get("target") == "hwpx":
            Path("result.hwpx").write_bytes(data)
            call("node", "/engine/reopen.mjs", "tables")
            sys.stdout.buffer.write(Path("tables.json").read_bytes())
            return
        if action == "create":
            spec = json.loads(data)
            studio = spec.pop("studio_report", False) is True
            if job.get("assets"):
                if not studio or set(job["assets"]) != {"photo.jpg"}:
                    raise ValueError("Unexpected assets")
                photo = base64.b64decode(job["assets"]["photo.jpg"], validate=True)
                if not photo.startswith(b"\xff\xd8") or len(photo) > 2 * 1024**2:
                    raise ValueError("Invalid photograph")
                Path("photo.jpg").write_bytes(photo)
            Path("input.json").write_text(json.dumps(spec, ensure_ascii=False))
            call(sys.executable, STUDIO / "build.py", "input.json", "result.hwpx")
            if studio:
                reserve_picture_lines(studio=True)
                Path("check-report").touch()
        elif action == "convert" and job.get("target") == "hwp":
            Path("input.hwpx").write_bytes(data)
            with (
                zipfile.ZipFile("input.hwpx") as src,
                zipfile.ZipFile("layout.hwpx", "w") as out,
            ):
                for name in src.namelist():
                    part = src.read(name)
                    if name.startswith("Contents/section") and name.endswith(".xml"):
                        part = part.replace(b"<hp:nbSpace/>", b" ")
                    out.writestr(name, part)
        elif action == "convert" and job.get("source") == "docx" and job.get("target") == "hwpx":
            Path("input.html").write_bytes(data)
            call("node", "/engine/import-word.mjs")
            reserve_picture_lines()
        elif action == "convert":
            Path("input.hwp").write_bytes(data)
            call(sys.executable, STUDIO / "hwp2hwpx.py", "input.hwp", "result.hwpx")
        elif action in {"edit", "checked_edit"}:
            Path("source.hwpx").write_bytes(data)
            edit(job["changes"], checked=action == "checked_edit")
        else:
            raise ValueError("Invalid job")
        call("node", "/engine/reopen.mjs")
        dst = Path("result.hwp" if job.get("target") == "hwp" else "result.hwpx")
        if not dst.is_file() or dst.is_symlink() or not 0 < dst.stat().st_size <= 20 * 1024**2:
            raise ValueError("Invalid document")
        sys.stdout.buffer.write(dst.read_bytes())


if __name__ == "__main__":
    main()
