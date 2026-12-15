"""Native PowerPoint objects in a 960 x 540 pt editorial grid."""

import io
import unicodedata

from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

from app.services.document_studio import theme as t


def width(text: str) -> float:
    return sum(
        1 if unicodedata.east_asian_width(ch) in ("W", "F") else 0.31 if ch == " " else 0.63
        for ch in text
    )


def lines(text: str, budget: float) -> list[str]:
    result = []
    current = ""
    for word in text.split():
        if current and width(current + " " + word) > budget:
            result.append(current)
            current = ""
        while width(word) > budget:
            count = max(1, next(i for i in range(1, len(word) + 1) if width(word[:i]) > budget) - 1)
            result.append(word[:count])
            word = word[count:]
        current = (current + " " + word).strip()
    return [*result, current]


def fill(shape, color: str):
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string(color)


def typeface(frame, text: str, pt: float, color: str, strong: bool, align=PP_ALIGN.LEFT):
    frame.clear()
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.word_wrap = False
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = Pt(0)
    p = frame.paragraphs[0]
    p.alignment = align
    p.space_after = p.space_before = Pt(0)
    p.line_spacing = 1.0
    r = p.add_run()
    r.text = text
    r.font.name = t.FONT
    r.font.bold = strong
    r.font.size = Pt(pt)
    r.font.color.rgb = RGBColor.from_string(color)
    properties = r._r.get_or_add_rPr()  # noqa: SLF001
    properties.set("lang", "ko-KR")
    face = OxmlElement("a:ea")
    face.set("typeface", t.FONT)
    properties.append(face)


class Page:
    def __init__(self, deck, index: int, tone: str):
        self.slide = deck.slides.add_slide(deck.slide_layouts[6])
        self.index = index
        self.dark = tone == t.DEEP
        fill(self.slide.background, tone)
        self.shapes = self.slide.shapes
        self.boxes: list[tuple[float, float, float, float]] = []

    def place(self, x, y, w, h):
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > 960.01 or y + h > 540.01:
            raise ValueError("Off-slide object")
        for lft, top, right, bottom in self.boxes:
            if min(x + w, right) - max(x, lft) > 0.2 and min(y + h, bottom) - max(y, top) > 0.2:
                raise ValueError(f"Overlapping content on slide {self.index}")
        self.boxes.append((x, y, x + w, y + h))

    def box(self, x, y, w, h, color: str, ellipse=False):
        kind = MSO_SHAPE.OVAL if ellipse else MSO_SHAPE.RECTANGLE
        obj = self.shapes.add_shape(kind, Pt(x), Pt(y), Pt(w), Pt(h))
        fill(obj, color)
        obj.line.fill.background()
        obj.shadow.inherit = False

    def photo(self, data: bytes, x, y, w, h):
        self.place(x, y, w, h)
        self.shapes.add_picture(io.BytesIO(data), Pt(x), Pt(y), Pt(w), Pt(h))

    def label(self, x, y, w, h, text, pt, color=None, strong=False, align=PP_ALIGN.LEFT, name=None):
        self.place(x, y, w, h)
        obj = self.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
        if name:
            obj.name = name
        actual = min(pt, w / max(1, width(text) * 1.03))
        if actual < 9:
            raise ValueError(f"Text cannot fit on slide {self.index}")
        typeface(
            obj.text_frame, text, actual, color or (t.PAPER if self.dark else t.INK), strong, align
        )

    def paragraph(self, x, y, w, h, text, pt, color, *, strong=False, spacing=1.44, limit=4):
        size = pt
        while size >= 10:
            wrapped = lines(text, w / (size * 1.04))
            if len(wrapped) <= limit and len(wrapped) * size * spacing <= h:
                break
            size -= 0.5
        else:
            raise ValueError(f"Paragraph cannot fit on slide {self.index}")
        for i, line in enumerate(wrapped):
            self.label(x, y + i * size * spacing, w, size * spacing, line, size, color, strong)

    def heading(self, title: str, section: str, source: str):
        self.box(44, 30, 18, 4, t.ORANGE)
        accent = t.MINT if self.dark else t.TEAL
        self.label(72, 20, 612, 23, section, 11, accent, True)
        self.label(766, 20, 148, 23, f"0{self.index}    /    06", 11, accent, True, PP_ALIGN.RIGHT)
        self.label(43, 51, 877, 60, title, 33, None, True, name="제목")
        self.box(44, 478, 872, 0.7, "467173" if self.dark else "C8DAD6")
        self.label(44, 486, 870, 26, source, 11, t.MINT if self.dark else t.MUTED)
