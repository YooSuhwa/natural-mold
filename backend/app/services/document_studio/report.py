"""Build a structured short or full brief using the pinned hwpx-studio renderer."""

import asyncio
import base64
import hashlib
import json
from xml.etree.ElementTree import Element

from app.services.artifacts import document_engine, document_properties, hangul, hangul_text
from app.services.document_studio import policy
from app.services.document_studio import theme as t
from app.services.document_studio.models import Analysis, Report, Step


def format_grid(sheet: Analysis) -> list[list[str]]:
    rows = [[str(row[0]), *(f"{int(n):,}" for n in row[1:])] for row in sheet.body()]
    if sheet.total:
        b, d, e = sheet.sums()
        rows.append(["합계", f"{b:,}", "", f"{d:,}", f"{e:,}", ""])
    return rows


def blocks(title: str, report: Report, sheet: Analysis) -> dict:
    def line(text, size: float = 11, color=t.INK, bold=False, prev=0, nxt=0):
        return [
            "line",
            text,
            {"size": size, "color": "#" + color, "bold": bold, "prev": prev, "nxt": nxt},
        ]

    def page(n, label):
        return [["page", n], line(f"0{n}    /    {label}", 10, t.TEAL, True, 0, 3)]

    def heading(text):
        return line(text, 22, t.DEEP, True, 0, 3)

    if report.focus not in [r[0] for r in sheet.rows]:
        raise ValueError("기준 항목이 분석표에 없습니다.")
    focus = next(row for row in sheet.body() if row[0] == report.focus)
    metrics = "     /     ".join(f"{sheet.headers[c]}   {int(focus[c]):,}" for c in (1, 3, 4))
    stages = [[step.period, step.action, step.check] for step in report.steps]
    content: list = [
        *page(1, title),
        heading(report.headline),
        ["para", report.summary, {"size": 11.5}],
        ["gap", 2],
    ]
    if report.image:
        content += [
            ["figure", "photo.jpg", 174],
            line("이미지는 이해를 돕기 위해 생성한 예시입니다.", 8.5, t.MUTED, False, 1, 2),
        ]
    for ev in report.evidence:
        content += [line(ev.source, 10, "BB5110", True, 4), line(ev.finding, 11.5, t.INK, True, 1)]
    content += [
        *page(2, sheet.period),
        heading(sheet.headers[0] + "별 운영 지표"),
        line(sheet.note, 10, t.MUTED, False, 0, 3),
        {
            "type": "table",
            "cols": [29, 26, 30, 33, 28, 28],
            "header": sheet.headers,
            "rows": format_grid(sheet),
            "aligns": ["LEFT", "RIGHT", "RIGHT", "RIGHT", "RIGHT", "RIGHT"],
            "row_h": 9.3,
            "size": 9.4,
            "total": sheet.total,
            "merge_labels": False,
            "zebra": True,
        },
        line(report.focus + "에서 주목할 점", 13, "BB5110", True, 6, 1),
        ["para", report.insight, {"size": 11}],
        line(sheet.headers[1] + " 비교", 13, t.DEEP, True, 6, 3),
        [
            "colchart",
            [r[0] for r in sheet.rows],
            [[r[1] for r in sheet.rows]],
            {
                "colors": ["#" + t.TEAL],
                "ymax": max(1, max(r[1] for r in sheet.rows) * 1.13),
                "h": 56.0,
                "fmt": "{:,.0f}",
                "size": 10,
            },
        ],
        *page(3, title),
        heading(report.focus + " 실행 계획"),
        line(metrics, 12.5, t.TEAL, True, 2, 5),
        line("단계별 확인 사항", 12, t.TEAL, True, 5, 2),
        {
            "type": "table",
            "cols": [36, 69, 69],
            "header": ["기간", "실행 항목", "확인할 지표"],
            "rows": stages,
            "aligns": ["LEFT", "LEFT", "LEFT"],
            "row_h": 14,
            "size": 10.5,
            "merge_labels": False,
            "zebra": True,
        },
        *[
            line(f"{i:02}    {step.detail}", 10.5, t.INK, False, 6, 2)
            for i, step in enumerate(report.steps, 1)
            if step.detail
        ],
        line("다음 단계의 판단 기준", 13, "BB5110", True, 9, 2),
        ["para", report.decision, {"size": 13, "bold": True}],
        line("자료와 가정", 13, t.TEAL, True, 9, 2),
        *[
            line(f"{i:02}    {ev.source}", 10, t.MUTED, False, 1, 1)
            for i, ev in enumerate(report.evidence, 1)
        ],
        ["para", sheet.note, {"size": 10}],
        ["para", report.workbook, {"size": 10}],
    ]
    return {
        "studio_report": True,
        "preset": "refined",
        "page_number": False,
        "margins": [18, 18, 18, 16],
        "theme": ["#" + t.TEAL, "#" + t.ORANGE],
        "overrides": {
            "font": dict.fromkeys(["body", "head", "display", "num", "table"], "Pretendard"),
            "color": {
                "head_fill": "#" + t.LIGHT,
                "ink": "#" + t.DEEP,
                "text": "#" + t.INK,
                "tint": "#" + t.LIGHT,
            },
        },
        "blocks": policy.compose(title, report, sheet, content) if report.topics else content,
    }


def text_of(node: Element) -> str:
    return "".join(hangul.content(t) for t in node.findall(".//{*}t"))


def table_rows(table: Element) -> list[list[str]]:
    return [[text_of(c) for c in r.findall("{*}tc")] for r in table.findall("{*}tr")]


def read(data: bytes, sheet: Analysis, workbook: str) -> Report:
    root, parts = hangul.section(data)
    if root.find(".//{*}tbl//{*}tbl") is not None:
        raise ValueError("Unexpected nested table")
    pages = [[value for _, value in lines] for lines in hangul_text.pages(root)]
    proof = [name for name in parts if name.startswith("BinData/")]
    if len(pages) == 10:
        tables = [table_rows(table) for table in root.findall(".//{*}tbl")]
        report = policy.decode(pages, tables, workbook, bool(proof))
        spec = blocks(pages[0][1], report, sheet)
        policy.verify(spec["blocks"], pages, tables)
    else:
        report = _short(root, pages, sheet, workbook, proof)
    (bars,) = root.findall(".//{*}container")
    chart = [text_of(b) for b in bars.findall("{*}rect") if b.find(".//{*}t") is not None]
    if chart != [f"{row[1]:,}" for row in sheet.rows] + [row[0] for row in sheet.rows]:
        raise ValueError("Stale report chart")
    if len(root.findall(".//{*}pic")) != len(proof) or len(proof) > 1:
        raise ValueError("Report photo mismatch")
    return report


def _short(
    root: Element, pages: list[list[str]], sheet: Analysis, workbook: str, proof: list[str]
) -> Report:
    cover, analysis, plan = pages
    overview, calendar = root.findall(".//{*}tbl")
    rows = table_rows(overview)
    if rows[0] != list(sheet.headers) or sorted(rows[1:]) != sorted(format_grid(sheet)):
        raise ValueError("한글 보고서와 엑셀의 데이터가 다릅니다. 보고서를 먼저 갱신해 주세요.")
    labels, *actions = table_rows(calendar)
    if labels != ["기간", "실행 항목", "확인할 지표"] or len(actions) != 3 or plan[-1] != workbook:
        raise ValueError("Unexpected action table or reference")
    steps = [Step(period=period, action=action, check=check) for period, action, check in actions]
    for line_text in plan[4:-7]:
        number, sep, detail = line_text.partition("    ")
        if not sep or number not in {"01", "02", "03"}:
            raise ValueError("Unexpected plan detail")
        steps[int(number) - 1].detail = detail
    report = Report.model_validate(
        {
            "kind": "hwpx",
            "studio": 1,
            "workbook": workbook,
            "image": "photo.jpg" if proof else None,
            "headline": cover[1],
            "summary": cover[2],
            "evidence": [{"source": cover[k], "finding": cover[k + 1]} for k in (-4, -2)],
            "focus": plan[1].removesuffix(" 실행 계획"),
            "insight": analysis[4],
            "steps": [step.model_dump() for step in steps],
            "decision": plan[-6],
        }
    )
    spec = blocks(cover[0].removeprefix("01    /    "), report, sheet)
    lines = [b[1] for b in spec["blocks"] if isinstance(b, list) and b[0] in ("para", "line")]
    if cover + analysis + plan != lines:
        raise ValueError("Report content changed")
    return report


def check(data: bytes, title: str, report: Report, sheet: Analysis, photo_hash: str | None) -> None:
    actual = read(data, sheet, report.workbook)
    root, parts = hangul.section(data)
    if (
        (
            hangul_text.pages(root)[0][1][1] != title
            if report.topics
            else text_of(root.findall("{*}p")[1]) != "01    /    " + title
        )
        or actual.model_copy(update={"image": report.image}) != report
        or bool(actual.image) != bool(report.image)
        or [hashlib.sha256(b).hexdigest() for k, b in parts.items() if k.startswith("BinData/")]
        != ([photo_hash] if photo_hash else [])
    ):
        raise ValueError("Report did not match source data")


async def build(title: str, report: Report, sheet: Analysis, photo: bytes | None) -> bytes:
    spec = blocks(title, report, sheet)
    assets = {"photo.jpg": base64.b64encode(photo).decode()} if photo else {}
    raw = await document_engine.run(
        "create", "json", "hwpx", json.dumps(spec, ensure_ascii=False).encode(), assets=assets
    )

    def finish():
        _, parts = hangul.section(raw)
        data = document_properties.hangul(raw, parts["version.xml"])
        check(data, title, report, sheet, hashlib.sha256(photo).hexdigest() if photo else None)
        return data

    return await asyncio.to_thread(finish)
