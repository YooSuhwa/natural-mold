from __future__ import annotations

import argparse
import copy
import io
import json
import os
import re
import struct
import sys
import tempfile
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from xml.etree import ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
TEMPLATE_PATH = SKILL_DIR / "assets" / "template.hwpx"

NS = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph"}
HP = "{" + NS["hp"] + "}"


def is_inside(root: Path, candidate: Path) -> bool:
    root = root.resolve()
    candidate = candidate.resolve()
    return candidate == root or candidate.is_relative_to(root)


def output_dir() -> Path:
    raw = os.environ.get("OUTPUTS_DIR") or os.environ.get("SKILL_OUTPUT_DIR")
    if not raw:
        raise ValueError("OUTPUTS_DIR is required")
    return Path(raw).resolve()


def resolve_input(candidate: str) -> Path:
    resolved = (SKILL_DIR / candidate).resolve()
    out = output_dir()
    if not is_inside(SKILL_DIR, resolved) and not is_inside(out, resolved):
        raise ValueError(f"input must stay inside {SKILL_DIR} or {out}")
    return resolved


def resolve_output(candidate: str) -> Path:
    out = output_dir()
    candidate_path = Path(candidate)
    if candidate_path.is_absolute():
        resolved = candidate_path.resolve()
    else:
        resolved = (out / candidate).resolve()
    if not is_inside(out, resolved):
        raise ValueError(f"output must stay inside {out}")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def required(data: dict, key: str, label: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}을 확인해 주세요.")
    return value


def normalize_inventors(data: dict) -> list[dict[str, str]]:
    people = data.get("inventors")
    if not isinstance(people, list) or not 1 <= len(people) <= 5:
        raise ValueError("이 양식에는 발명자 1~5명을 적을 수 있습니다. 인원을 확인해 주세요.")
    result = []
    total = Decimal(0)
    for i, person in enumerate(people, 1):
        if not isinstance(person, dict):
            raise ValueError(f"{i}번째 발명자 정보를 확인해 주세요.")
        fields = {
            key: required(person, key, f"{i}번째 발명자의 {label}")
            for key, label in (
                ("kor", "한글 이름"),
                ("eng", "영문 이름"),
                ("dept", "소속"),
                ("role", "직책"),
            )
        }
        share = person.get("share")
        percent = ""
        if share is not None and share != "":
            raw = str(share).strip().removesuffix("%")
            if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,12})?", raw):
                raise ValueError(f"{i}번째 발명자의 지분율을 확인해 주세요.")
            total += Decimal(raw)
            percent = raw + "%"
        result.append({**fields, "share": percent})
    if total > 100:
        raise ValueError("발명자 지분율의 합이 100%를 넘습니다.")
    return result


def normalize_data(data: dict) -> dict:
    title = required(data, "title" if "title" in data else "invention_title", "발명의 명칭")
    abstract = required(data, "abstract", "발명 요약")
    background = required(data, "background", "배경 설명")
    date_text = required(data, "date", "신고일")
    try:
        report_date = date.fromisoformat(date_text.replace(" ", "").rstrip(".").replace(".", "-"))
    except ValueError as exc:
        raise ValueError("신고일을 연월일 형식으로 입력해 주세요.") from exc
    for key in ("claims", "effects"):
        items = data.get(key, [])
        if (
            not isinstance(items, list)
            or (key == "claims" and not items)
            or any(not isinstance(x, str) or not x.strip() for x in items)
        ):
            raise ValueError(f"{key} 목록을 확인해 주세요.")
    return {
        "title": title,
        "abstract": abstract,
        "background": background,
        "claims": data["claims"],
        "effects": data.get("effects", []),
        "date": report_date,
        "inventors": normalize_inventors(data),
    }


def child(node: ET.Element, path: str) -> ET.Element:
    found = node.find(path)
    if found is None:
        raise ValueError("특허 양식의 구조를 확인해 주세요.")
    return found


def fill_inventors(table: ET.Element, people: list[dict[str, str]]) -> None:
    rows = table.findall("hp:tr", NS)
    if len(rows) != 16:
        raise ValueError("발명자 표의 행 수를 확인해 주세요.")
    unused = rows[1 + 3 * len(people) :]
    removed = 0
    for row in unused:
        removed += int(child(row[-1], "{*}cellSz").attrib["height"])
        table.remove(row)
    table.set("rowCnt", str(1 + 3 * len(people)))
    child(rows[1][0], "{*}cellSpan").set("rowSpan", str(3 * len(people)))
    for size in (child(table, "{*}sz"), child(rows[1][0], "{*}cellSz")):
        size.set("height", str(int(size.attrib["height"]) - removed))
    for i, person in enumerate(people):
        name, _, job = rows[1 + 3 * i : 4 + 3 * i]
        kor, eng = name[-3].findall(".//hp:t", NS)
        kor.text = "(한글) " + person["kor"]
        eng.text = "(영문) " + person["eng"]
        for cell, key in ((name[-1], "share"), (job[-3], "dept"), (job[-1], "role")):
            child(cell, ".//{*}t").text = person[key]


def check_inventors(xml: bytes, people: list[dict[str, str]]) -> None:
    table = child(ET.fromstring(xml), ".//{*}tbl")  # noqa: S314 - bundled template or its own serialized output
    rows = table.findall("hp:tr", NS)
    if len(rows) != 1 + 3 * len(people):
        raise ValueError("발명자 인원이 입력과 다릅니다.")
    for i, person in enumerate(people):
        name, _, job = rows[1 + 3 * i : 4 + 3 * i]
        values = ["".join(c.itertext()) for c in (name[-3], name[-1], job[-3], job[-1])]
        if values != [
            f"(한글) {person['kor']}(영문) {person['eng']}",
            person["share"],
            person["dept"],
            person["role"],
        ]:
            raise ValueError(f"{i + 1}번째 발명자 정보가 입력과 다릅니다.")


def fill_section(xml: bytes, data: dict) -> bytes:
    # Preserve the template's namespace prefixes for HWPX readers.
    for _, namespace in ET.iterparse(io.BytesIO(xml), events=["start-ns"]):  # noqa: S314 - bundled template or its own serialized output
        prefix, uri = cast(tuple[str, str], namespace)
        ET.register_namespace(prefix, uri)
    root = ET.fromstring(xml)  # noqa: S314 - bundled template or its own serialized output
    people, report, spec = root.findall(".//hp:tbl", NS)
    fill_inventors(people, data["inventors"])
    rows = report.findall("hp:tr", NS)
    child(rows[1][-1], ".//{*}t").text = data["title"]
    child(rows[2][-1], ".//{*}t").text = data["abstract"] + " " + data["background"]
    _, _, when, signer = rows[3].findall(".//hp:t", NS)
    when.text = "신고연월일 " + data["date"].strftime("%Y. %m. %d.")
    signer.text = f"신  고  인    {data['inventors'][0]['kor']} (인)  "
    _, heading, body = spec.findall("hp:tr", NS)
    _, title = heading.findall(".//hp:t", NS)
    title.text = data["title"]
    paragraphs = child(body, ".//{*}subList")
    paragraphs[:] = []

    def add(text: str, char: str, para: str) -> None:
        p = ET.SubElement(
            paragraphs,
            HP + "p",
            id="0",
            paraPrIDRef=para,
            styleIDRef="0",
            pageBreak="0",
            columnBreak="0",
            merged="0",
        )
        run = ET.SubElement(p, HP + "run", charPrIDRef=char)
        ET.SubElement(run, HP + "t").text = text

    add("발명의 개요", "14", "20")
    add(data["abstract"], "12", "0")
    add("배경기술", "14", "20")
    add(data["background"], "12", "0")
    for i, claim in enumerate(data["claims"], 1):
        add(f"청구항 {i}", "20", "26")
        add(claim, "10", "25")
    if data["effects"]:
        add("발명의 효과", "15", "21")
        for effect in data["effects"]:
            add(effect, "10", "24")
    for p in root.iter(HP + "p"):
        for layout in p.findall("hp:linesegarray", NS):
            p.remove(layout)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def patch_local_header_flags(zip_path: Path, flag_bits_map: dict[str, int]) -> None:
    data = bytearray(zip_path.read_bytes())
    offset = 0
    while offset < len(data) - 4:
        if data[offset : offset + 4] != b"PK\x03\x04":
            offset += 1
            continue
        fname_len = struct.unpack_from("<H", data, offset + 26)[0]
        extra_len = struct.unpack_from("<H", data, offset + 28)[0]
        fname = data[offset + 30 : offset + 30 + fname_len].decode("utf-8", errors="replace")
        if fname in flag_bits_map:
            struct.pack_into("<H", data, offset + 6, flag_bits_map[fname])
        comp_size = struct.unpack_from("<I", data, offset + 18)[0]
        offset += 30 + fname_len + extra_len + comp_size
    zip_path.write_bytes(data)


def package_hwpx(
    template_path: Path, modified_contents: dict[str, bytes], output_path: Path
) -> None:
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(template_path, "r") as original:
        for info in original.infolist():
            copied = copy.copy(info)
            data = modified_contents.get(info.filename, original.read(info.filename))
            entries.append((copied, data))
    with zipfile.ZipFile(output_path, "w") as output:
        for original_info, data in entries:
            info = copy.copy(original_info)
            info.compress_size = 0
            info.file_size = 0
            info.CRC = 0
            info.header_offset = 0
            output.writestr(info, data)
            output.filelist[-1].flag_bits = original_info.flag_bits
    patch_local_header_flags(output_path, {info.filename: info.flag_bits for info, _ in entries})


def generate(input_path: Path, output_path: Path) -> None:
    data = normalize_data(json.loads(input_path.read_text(encoding="utf-8")))
    with zipfile.ZipFile(TEMPLATE_PATH, "r") as archive:
        section = fill_section(archive.read("Contents/section0.xml"), data)
        hpf = archive.read("Contents/content.hpf")
        version = archive.read("version.xml").decode()
    version = re.sub(r'application="[^"]*"', 'application="몰디"', version)
    version = re.sub(r'appVersion="[^"]*"', 'appVersion="0.1.2"', version)
    iso = data["date"].isoformat().encode() + b"T00:00:00Z"
    hpf = re.sub(rb'(name="ModifiedDate"[^>]*>)[^<]*', lambda m: m[1] + iso, hpf)
    with tempfile.TemporaryDirectory(dir=output_path.parent) as work:
        candidate = Path(work) / "candidate.hwpx"
        package_hwpx(
            TEMPLATE_PATH,
            {
                "Contents/section0.xml": section,
                "Contents/content.hpf": hpf,
                "version.xml": version.encode(),
            },
            candidate,
        )
        with zipfile.ZipFile(candidate) as archive:
            check_inventors(archive.read("Contents/section0.xml"), data["inventors"])
        candidate.replace(output_path)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Generate Korean patent-style HWPX document.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    input_path = resolve_input(args.input)
    output_path = resolve_output(args.output)
    generate(input_path, output_path)
    print(
        json.dumps(
            {"ok": True, "file": output_path.name, "path": str(output_path)},
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
