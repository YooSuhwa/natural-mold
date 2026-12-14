"""Build and independently reopen an editable six-slide decision brief."""

import asyncio
import hashlib
import io
import re

from defusedxml import ElementTree
from pptx import Presentation
from pptx.enum.text import PP_ALIGN
from pptx.util import Pt

from app.services.artifacts import document_engine, office_checks, office_fields, slide_charts
from app.services.document_studio import native
from app.services.document_studio import theme as t
from app.services.document_studio.layout import Page
from app.services.document_studio.models import Analysis, Deck, Report
from app.services.document_studio.report import format_grid

TAG = "moldy.brief.v1"


def first_measure(text: str) -> str | None:
    matches = re.findall(
        r"(?<![\d,])\d[\d,]*(?:\.\d+)?(?:\s*[만천억]\s*[\d,]*){0,2}\s*(?:대|기|회|명|건|곳|개|%|분|원|km|kWh)",
        text,
    )
    return max(matches, key=len, default=None)


def rings(page: Page, x: float, y: float, size: float, ink: str, base: str, count: int):
    for i in range(count):
        offset = i * size / (count * 2.5)
        d = size - 2 * offset
        page.box(x + offset, y + offset, d, d, ink, True)
        page.box(x + offset + 1, y + offset + 1, d - 2, d - 2, base, True)


def cover(page: Page, doc: Deck, report: Report, sheet: Analysis, image: bytes | None):
    page.box(0, 0, 480, 540, "032D34")
    rings(page, 241, 18, 218, "10505A", "032D34", 8)
    page.box(316, 93, 68, 68, t.ORANGE, True)
    page.box(0, 118, 480, 253, "032D34")
    for i, color in enumerate(("09505A", "08716F", "0B9181", "45B6A4", "BDFADE")):
        page.box(44, 397 + i * 7, 392 - i * 42, 3, color)
    page.box(44, 42, 23, 5, t.ORANGE)
    page.label(81, 31, 351, 25, sheet.period, 11, t.MINT, True)
    page.paragraph(
        44, 139, 397, 155, doc.titles[0], 54, t.PAPER, strong=True, spacing=1.25, limit=3
    )
    page.paragraph(45, 301, 384, 87, report.headline, 17, t.MINT, limit=3)
    page.label(44, 462, 372, 31, report.focus + "    /    실행 제안", 13, t.PAPER, True)
    if image:
        page.photo(image, 481.2, 0, 478.8, 540)
        page.box(476, 0, 6, 540, t.ORANGE)
        page.box(476, 0, 6, 271, t.MINT)
    else:
        page.box(480, 0, 480, 540, t.TEAL)
        page.box(568, 118, 300, 300, t.ORANGE, True)
        page.label(540, 198, 352, 120, f"{sheet.sums()[0]:,}", 51, t.DEEP, True, PP_ALIGN.CENTER)
        page.label(560, 318, 312, 38, sheet.headers[1] + " 합계", 16, t.DEEP, True, PP_ALIGN.CENTER)


def research(page: Page, doc: Deck, report: Report):
    page.heading(
        doc.titles[1],
        "근거 자료",
        "자료    " + "     /     ".join(e.source for e in report.evidence),
    )
    page.box(28, 125, 432, 224, "D5F3E9")
    page.box(492, 125, 440, 224, "FFE7CF")
    for x, color in [(430, t.TEAL), (897, "DD6014")]:
        page.box(x, 140, 14, 14, color, True)
    for i, e in enumerate(report.evidence):
        x = 44 + i * 464
        page.label(x, 138, 372, 24, e.source, 13, t.TEAL, True)
        number = first_measure(e.finding)
        if number:
            page.label(x, 169, 407, 81, number, 59, t.DEEP if not i else "B8440B", True)
        page.paragraph(
            x,
            260 if number else 181,
            392,
            82 if number else 135,
            e.finding,
            16 if number else 21,
            t.MUTED if number else t.INK,
            strong=not number,
            limit=3,
        )
    page.box(44, 367, 872, 83, t.DEEP)
    page.box(44, 367, 6, 83, t.ORANGE)
    page.paragraph(68, 382, 818, 64, report.summary, 16, t.PAPER, strong=True, limit=2)


def activity(page: Page, doc: Deck, report: Report, sheet: Analysis):
    page.heading(doc.titles[2], "운영 지표", sheet.note)
    page.label(44, 125, 550, 30, sheet.headers[1] + "   /   " + sheet.period, 14, t.TEAL, True)
    amount = next(row[1] for row in sheet.rows if row[0] == report.focus)
    page.box(628, 133, 288, 312, "032D34")
    page.box(628, 133, 288, 6, t.ORANGE)
    rings(page, 786, 313, 114, "186469", "032D34", 6)
    page.label(652, 159, 240, 28, sheet.headers[1] + " 합계", 14, t.MINT, True)
    page.label(650, 190, 244, 68, f"{sheet.sums()[0]:,}", 42, t.PAPER, True)
    page.box(652, 280, 240, 1, "507975")
    page.label(652, 306, 235, 26, report.focus + "   /   " + sheet.headers[1], 14, t.MINT, True)
    page.label(650, 340, 244, 59, f"{amount:,}", 36, t.ORANGE, True)
    native.columns(page, sheet, report.focus)


def comparison(page: Page, doc: Deck, report: Report, sheet: Analysis):
    page.heading(doc.titles[3], "항목별 비교", sheet.note)
    native.data_table(page, sheet, report.focus)
    page.box(44, 412, 872, 58, t.DEEP)
    page.box(44, 412, 7, 58, t.ORANGE)
    page.paragraph(62, 420, 836, 50, report.insight, 14, t.PAPER, strong=True, limit=2)


def timeline(page: Page, doc: Deck, report: Report):
    page.heading(doc.titles[4], "실행 일정", "기준 문서    " + doc.report)
    for i in range(3):
        x = 34 + i * 294
        page.box(x, 126, 282, 333, ("0A5055", "086563", "087B71")[i])
        page.box(x, 126, 282, 5, t.ORANGE if i == 2 else t.MINT)
        rings(page, x + 217, 138, 42, "74CBB8", ("0A5055", "086563", "087B71")[i], 3)
    page.box(56, 188, 840, 1.2, "75AAA3")
    for i, step in enumerate(report.steps):
        x = 48 + i * 294
        emph = i == 2
        page.label(x, 136, 192, 34, step.period, 17, t.ORANGE if emph else t.MINT, True)
        page.box(x + 2, 182, 13, 13, t.ORANGE if emph else t.MINT, True)
        page.paragraph(
            x, 217, 262, 71, step.action, 21, t.PAPER, strong=True, spacing=1.32, limit=2
        )
        page.paragraph(x, 298, 255, 60, step.check, 15, t.MINT, strong=True, limit=2)
        if step.detail:
            page.paragraph(x, 360, 244, 93, step.detail, 13, t.PAPER, limit=4)


def conclusion(page: Page, doc: Deck, report: Report, sheet: Analysis, image: bytes | None):
    if image:
        page.photo(image, 0, 0, 479, 540)
    else:
        page.box(0, 0, 479, 540, t.DEEP)
        page.label(36, 185, 407, 86, report.focus, 52, t.PAPER, True, PP_ALIGN.CENTER)
        page.label(35, 295, 409, 34, sheet.period, 14, t.MINT, True, PP_ALIGN.CENTER)
    page.box(479, 0, 481, 540, "FBEDCE")
    rings(page, 801, 13, 140, "F9BB74", "FBEDCE", 6)
    page.box(849, 61, 44, 44, t.ORANGE, True)
    page.box(479, 0, 7, 540, t.ORANGE)
    page.box(522, 43, 19, 4, t.ORANGE)
    page.label(555, 31, 356, 27, "결정할 사항     /     06", 12, t.TEAL, True)
    page.paragraph(
        520, 128, 402, 129, doc.titles[5], 40, t.DEEP, strong=True, spacing=1.28, limit=3
    )
    page.paragraph(522, 273, 387, 141, report.decision, 17, t.INK, limit=4)
    page.box(522, 451, 394, 0.75, "BBD5CD")
    page.label(522, 461, 394, 33, sheet.period, 12, t.TEAL, True)


def render(
    title: str, doc: Deck, report: Report, sheet: Analysis, images: dict[str, bytes]
) -> bytes:
    presentation = Presentation()
    presentation.slide_width = Pt(960)
    presentation.slide_height = Pt(540)
    props = presentation.core_properties
    props.title = title
    props.author = "몰디"
    props.last_modified_by = "몰디"
    props.comments = TAG
    props.subject = doc.report
    cover(Page(presentation, 1, t.DEEP), doc, report, sheet, images.get("cover"))
    research(Page(presentation, 2, "F3F8F5"), doc, report)
    activity(Page(presentation, 3, t.PAPER), doc, report, sheet)
    comparison(Page(presentation, 4, t.PAPER), doc, report, sheet)
    timeline(Page(presentation, 5, t.DEEP), doc, report)
    conclusion(Page(presentation, 6, "F3F8F5"), doc, report, sheet, images.get("detail"))
    out = io.BytesIO()
    presentation.save(out)
    return native.package(out.getvalue(), sheet)


def check(
    data: bytes, doc: Deck, report: Report, sheet: Analysis, photo_hashes: dict[str, str]
) -> None:
    from app.services.artifacts.print_charts import PrintedSeries, compact

    parts = office_checks.check_office(data, "pptx")
    paths = office_fields.slides(parts, "pptx")
    pages = [ElementTree.fromstring(parts[path]) for path in paths]
    if len(pages) != 6 or [len(page.findall(".//{*}graphicFrame")) for page in pages] != [
        0,
        0,
        1,
        1,
        0,
        0,
    ]:
        raise ValueError("Unexpected slide layout")
    selected = next(row for row in sheet.rows if row[0] == report.focus)
    extra = [
        [report.headline, report.focus, sheet.period],
        [
            report.summary,
            *(value for item in report.evidence for value in (item.source, item.finding)),
        ],
        [f"{sheet.sums()[0]:,}", report.focus, f"{selected[1]:,}"],
        [report.insight],
        [
            doc.report,
            *(
                text
                for step in report.steps
                for text in (step.period, step.action, step.check, step.detail)
                if text
            ),
        ],
        [report.decision],
    ]
    for i, (page, title, fragments) in enumerate(zip(pages, doc.titles, extra, strict=True)):
        text = compact("".join(t.text or "" for t in page.findall(".//{*}t")))
        if any(compact(fragment) not in text for fragment in [title, *fragments]):
            raise ValueError("Slide does not match its sources")
        photos = page.findall(".//{*}pic")
        role = {0: "cover", 5: "detail"}.get(i, "")
        if len(photos) != int(role in photo_hashes):
            raise ValueError("Unexpected picture count")
        if photos:
            blip = slide_charts.one(photos[0], "blip")
            rid = blip.attrib[f"{{{slide_charts.REL}}}embed"]
            links = ElementTree.fromstring(parts[f"ppt/slides/_rels/slide{i + 1}.xml.rels"])
            (target,) = [
                link.attrib["Target"]
                for link in links
                if link.get("Id") == rid and link.get("Type") == slide_charts.REL + "/image"
            ]
            if (
                not re.fullmatch(r"\.\./media/image\d+\.jpg", target)
                or hashlib.sha256(parts["ppt/" + target[3:]]).hexdigest() != photo_hashes[role]
            ):
                raise ValueError("Slide photo mismatch")
    table = slide_charts.one(pages[3], "tbl")
    grid = [
        ["".join(t.text or "" for t in c.findall(".//{*}t")) for c in tr.findall("{*}tc")]
        for tr in table.findall("{*}tr")
    ]
    if grid != [list(sheet.headers), *format_grid(sheet)]:
        raise ValueError("Slide table mismatch")
    series = PrintedSeries(
        name=sheet.headers[1],
        categories=[row[0] for row in sheet.rows],
        values=[row[1] for row in sheet.rows],
    )
    slide_charts.verify(parts, paths[2], slide_charts.one(pages[2], "graphicFrame"), 1, series)


async def build(
    title: str, doc: Deck, report: Report, sheet: Analysis, images: dict[str, bytes]
) -> bytes:
    def assemble():
        data = render(title, doc, report, sheet, images)
        check(
            data, doc, report, sheet, {k: hashlib.sha256(v).hexdigest() for k, v in images.items()}
        )
        return data

    data = await asyncio.to_thread(assemble)
    if await document_engine.run("check", "pptx", "pptx", data) != data:
        raise ValueError("The audit changed the slides")
    return data
