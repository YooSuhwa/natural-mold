"""Ten-page decision brief using hwpx-studio paragraphs, tables and chart primitives."""

from app.services.document_studio import theme as t
from app.services.document_studio.models import Analysis, Report


def compose(title: str, doc: Report, sheet: Analysis, short: list) -> list:
    if not doc.topics:
        raise ValueError("Missing topics")
    pages: list = []

    def line(text, size: float = 11, color=t.INK, bold=False, before=0, after=0):
        pages.append(
            [
                "line",
                text,
                {"size": size, "color": "#" + color, "bold": bold, "prev": before, "nxt": after},
            ]
        )

    def body(text, size=12):
        pages.append(["para", text, {"size": size}])

    def section(label):
        line(label, 13, t.TEAL, True, 9, 4)

    def start(n, category, heading):
        pages.append(["page", n])
        line(f"{n:02}    /    {category}", 10, t.TEAL, True, 0, 7)
        line(heading, 20 if len(heading) > 21 else 23, t.DEEP, True, 0, 5)

    def table(cols, labels, rows, height=12):
        pages.append(
            {
                "type": "table",
                "cols": cols,
                "header": labels,
                "rows": rows,
                "aligns": ["LEFT"] * len(cols),
                "row_h": height,
                "size": 10.5,
                "merge_labels": False,
                "zebra": True,
            }
        )

    def note(text):
        line("검토 의견", 11, "BC4D0A", True, 8, 2)
        body(text, 13)

    overview, schedule = [x for x in short if isinstance(x, dict)]
    bars = next(x for x in short if isinstance(x, list) and x[0] == "colchart")
    selected = next(row for row in sheet.body() if row[0] == doc.focus)
    start(1, "정책 검토안", title)
    line(doc.headline, 15, t.TEAL, True, 0, 7)
    if doc.image:
        pages.append(["figure", "photo.jpg", 174])
        line("사업 구상을 시각화한 생성 이미지입니다.", 9, t.MUTED, False, 1, 2)
    section("검토 목적")
    body(doc.summary, 12)
    line(sheet.period, 11, "BC4D0A", True, 6, 1)
    line(sheet.note, 9.3, t.MUTED)
    start(2, "검토 요약", "주요 안건과 검토 순서")
    body(doc.summary, 13)
    section("검토 대상    /    " + doc.focus)
    body(doc.insight)
    section("보고 순서")
    table(
        [25, 90, 59],
        ["쪽", "검토 항목", "구분"],
        [
            ["03", "기초 자료와 산출 기준", "현황"],
            ["04", "규모와 항목별 비교", "분석"],
            *[[f"{i:02}", topic.title, "세부 검토"] for i, topic in enumerate(doc.topics, 5)],
            ["09", "실행 일정과 확인 사항", "추진 계획"],
            ["10", "판단 기준과 자료 출처", "결정 요청"],
        ],
        10,
    )
    note(doc.decision)
    start(3, "현황 자료", sheet.headers[0] + "별 운영 지표")
    line(sheet.period, 12, t.TEAL, True, 1, 3)
    body(sheet.note)
    pages.append(["gap", 5])
    pages.append({**overview, "row_h": 10.5})
    section("산출 기준")
    body(f"{sheet.headers[3]} 산식    {sheet.headers[1]} × {sheet.headers[2]}")
    line("근거 자료    /    " + doc.workbook, 9.5, t.MUTED, False, 3)
    note(doc.insight)
    start(4, "규모 분석", sheet.headers[1] + " 비교")
    line(sheet.note, 9.5, t.MUTED, False, 1, 6)
    pages.append([*bars[:3], {**bars[3], "h": 72}])
    section("전체 규모와 검토 대상 비교")
    table(
        [46, 57, 71],
        ["지표", "전체 합계", doc.focus],
        [
            [sheet.headers[c], f"{n:,}", f"{int(selected[c]):,}"]
            for c, n in zip((1, 3, 4), sheet.sums(), strict=True)
        ],
    )
    note(doc.insight)
    for n, topic in enumerate(doc.topics, 5):
        start(n, f"세부 검토    {n - 4:02}", topic.title)
        body(topic.lead, 13)
        pages.append(["gap", 7])
        pages.append(
            [
                "flow",
                [[f"검토 항목  {i:02}", label] for i, (label, _) in enumerate(topic.points, 1)],
                {"body_h": 13, "size": 10},
            ]
        )
        for i, (label, detail) in enumerate(topic.points, 1):
            section(f"{i:02}     {label}")
            body(detail)
        note(topic.recommendation)
    start(9, "추진 계획", doc.focus + " 실행 일정")
    body(doc.summary)
    pages.append(["gap", 6])
    pages.append(schedule)
    for i, step in enumerate(doc.steps, 1):
        section(f"{i:02}     {step.period}")
        body(step.detail or step.action)
    note(doc.decision)
    start(10, "결정 요청", "판단 기준과 자료 출처")
    line("결정할 사항", 12, "BC4D0A", True, 1, 3)
    body(doc.decision, 15)
    section("검토 근거")
    for i, ev in enumerate(doc.evidence, 1):
        line(f"{i:02}     {ev.source}", 12, t.DEEP, True, 5, 2)
        body(ev.finding)
    section("분석 자료")
    line(doc.workbook, 11, t.DEEP, True, 1, 3)
    body(sheet.note)
    section("검토 대상")
    body(doc.insight)
    return pages


def decode(
    pages: list[list[str]], tables: list[list[list[str]]], workbook: str, photo: bool
) -> Report:
    cover, summary, _, metrics, *rest = pages
    schedule, decision = rest[-2:]
    if len(tables) != 8 or len(schedule) != 11 or len(decision) != 14 or decision[10] != workbook:
        raise ValueError("Incomplete plan")
    topics = []
    for section in rest[:4]:
        topics.append(
            {
                "title": section[1],
                "lead": section[2],
                "points": [(section[k].split("     ", 1)[1], section[k + 1]) for k in (3, 5, 7)],
                "recommendation": section[10],
            }
        )
    return Report.model_validate(
        {
            "kind": "hwpx",
            "studio": 1,
            "workbook": workbook,
            "image": "photo.jpg" if photo else None,
            "headline": cover[2],
            "summary": summary[2],
            "focus": tables[2][0][2],
            "insight": metrics[-1],
            "steps": [
                {
                    "period": period,
                    "action": action,
                    "check": check,
                    "detail": schedule[4 + i * 2] if schedule[4 + i * 2] != action else None,
                }
                for i, (period, action, check) in enumerate(tables[-1][1:])
            ],
            "evidence": [
                {"source": decision[i].split("     ", 1)[1], "finding": decision[i + 1]}
                for i in (5, 7)
            ],
            "decision": decision[3],
            "topics": topics,
        }
    )


def verify(spec: list, pages: list[list[str]], tables: list[list[list[str]]]):
    lines = []
    expected = []
    for b in spec:
        if isinstance(b, dict):
            expected.append([list(b["header"]), *b["rows"]])
        elif b[0] == "flow":
            expected.append([list(group) for group in zip(*b[1], strict=True)])
        elif b[0] in ("para", "line"):
            lines.append(b[1])
    if [s for page in pages for s in page] != lines or len(expected) != len(tables):
        raise ValueError("Unexpected brief content")
    for i, (want, actual) in enumerate(zip(expected, tables, strict=True)):
        if i == 1 and actual[0] == want[0] and sorted(actual[1:]) == sorted(want[1:]):
            continue
        if want != actual:
            raise ValueError("한글 보고서와 원본 데이터가 일치하지 않습니다.")
