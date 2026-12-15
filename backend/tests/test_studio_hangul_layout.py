import io
import zipfile

import pytest

from app.services.artifacts import hangul
from app.services.document_studio import authored
from app.services.document_studio.sources import SourceError


def package(paragraphs):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr("Contents/content.hpf", "<hpf/>")
        archive.writestr("version.xml", '<version application="Studio"/>')
        archive.writestr("Contents/header.xml", '<header><charPr id="3" height="920"/></header>')
        archive.writestr("BinData/photo.png", b"original")
        archive.writestr(
            hangul.SECTION,
            f'<section xmlns="http://www.hancom.co.kr/hwpml/2011/paragraph">{paragraphs}</section>',
        )
    return raw.getvalue()


PHOTO = '<pic><sz width="44000" height="27099"/><pos treatAsChar="1"/></pic>'
TEXT = '<p><run charPrIDRef="3"><t>운행 일정</t></run></p>'
SCENE = f"""
<p><run>{PHOTO}<t/></run></p>
{TEXT}
<p><run><tbl><sz width="51024" height="2268"/><pos treatAsChar="1"/>
<outMargin top="0" bottom="0"/>
<caption side="TOP"><subList>{TEXT}</subList></caption>
<tr>
  <tc><subList vertAlign="TOP">{TEXT}{TEXT}</subList>
  <cellSz width="20000" height="2268"/><cellSpan rowSpan="1"/></tc>
  <tc><subList vertAlign="CENTER">
  <p><run charPrIDRef="3"><t>근거<lineBreak/>담당 미정</t></run></p></subList>
  <cellSz width="31024" height="2268"/><cellSpan rowSpan="1"/>
  <cellMargin top="283" bottom="283"/></tc>
</tr></tbl><t/></run></p>
"""


def test_inline_photo_does_not_cover_the_following_paragraph():
    data, stats = authored.inspect(package(SCENE), "hwpx")
    root, parts = hangul.section(data)
    assert stats["pictures"] == 1
    assert parts["BinData/photo.png"] == b"original"
    line = root[0].find("./{*}linesegarray/{*}lineseg")
    assert line is not None and int(line.attrib["vertsize"]) == 27099
    assert root[1].find("{*}linesegarray") is None


def test_table_title_and_multiline_cells_reserve_space_before_review():
    data, stats = authored.inspect(package(SCENE), "hwpx")
    root, _ = hangul.section(data)
    assert stats["tables"] == 1
    table = root[2].find("./{*}run/{*}tbl")
    assert table is not None
    title = table.find(".//{*}caption//{*}lineseg")
    assert title is not None and title.attrib["textheight"] == "920"
    stacked = table.find(".//{*}tc/{*}subList")
    assert stacked is not None and stacked.get("vertAlign") == "CENTER"
    heights = {int(s.attrib["height"]) for s in table.findall(".//{*}cellSz")}
    assert len(heights) == 1 and min(heights) > 2268
    size = table.find("./{*}sz")
    assert size is not None and int(size.attrib["height"]) in heights
    before, _ = hangul.section(package(SCENE))
    assert list(root.itertext()) == list(before.itertext())
    again, _ = authored.inspect(data, "hwpx")
    assert again == data


def test_icons_reserve_their_own_line_in_a_cell_without_changing_inline_labels():
    card = SCENE.replace('vertAlign="TOP">', f'vertAlign="TOP"><p><run>{PHOTO}<t/></run></p>')
    data, _ = authored.inspect(package(card), "hwpx")
    root, _ = hangul.section(data)
    icon = root[2].find(".//{*}tc/{*}subList/{*}p/{*}linesegarray/{*}lineseg")
    assert icon is not None and icon.get("vertsize") == "27099"


@pytest.mark.parametrize(
    "paragraphs",
    [
        f"<p><run>{PHOTO}<t>사진과 같은 줄</t></run></p>",
        f"<p><run>{PHOTO}</run><linesegarray><lineseg vertsize='735'/></linesegarray></p>",
        f"<p><run>{PHOTO.replace('treatAsChar=', 'other=')}</run></p>",
        SCENE.replace('treatAsChar="1"', 'treatAsChar="0"'),
    ],
)
def test_leave_explicit_geometry_and_mixed_content_alone(paragraphs):
    raw = package(paragraphs)
    data, _ = authored.inspect(raw, "hwpx")
    with zipfile.ZipFile(io.BytesIO(raw)) as before, zipfile.ZipFile(io.BytesIO(data)) as after:
        assert before.read(hangul.SECTION) == after.read(hangul.SECTION)


@pytest.mark.parametrize("issue", ["placeholder", "table_overlap", "body_clip"])
def test_prevent_publication_of_incomplete_and_overprinted_pages(issue):
    with pytest.raises(SourceError, match="4쪽"):
        authored.check_layout([{"page": 4, "issues": [issue]}])


def test_decorated_caption_accounts_for_all_text_runs():
    caption = TEXT.replace("</run>", '</run><run charPrIDRef="3"><t>사실</t></run>')
    raw = package(SCENE.replace(f"<subList>{TEXT}</subList>", f"<subList>{caption}</subList>"))
    data, _ = authored.inspect(raw, "hwpx")
    root, _ = hangul.section(data)
    lines = root.findall(".//{*}caption//{*}lineseg")
    assert len(lines) == 1 and lines[0].get("textheight") == "920"
    assert [n.text for n in root.findall(".//{*}caption//{*}t")] == ["운행 일정", "사실"]


def diagram():
    picture = PHOTO.replace("44000", "1587").replace("27099", "1587")
    return f"""
    <p><run><polygon><curSz width="12529" height="3685"/>
    <drawText><textMargin left="283" right="1587" top="113" bottom="113"/>
    <subList vertAlign="CENTER">
      <p><run>{picture}<t/></run></p>
      {TEXT}
    </subList></drawText></polygon></run></p>
    """


def test_icon_and_label_inside_flowchart_share_a_complete_layout():
    data, _ = authored.inspect(package(diagram()), "hwpx")
    root, _ = hangul.section(data)
    labels = root.findall(".//{*}drawText/{*}subList/{*}p/{*}linesegarray/{*}lineseg")
    assert len(labels) == 2
    icon, label = labels
    assert int(icon.attrib["vertsize"]) == 1587
    assert int(label.attrib["vertpos"]) > 1587
    assert int(label.attrib["vertpos"]) + int(label.attrib["vertsize"]) <= 3685 - 226
    assert int(label.attrib["horzsize"]) == 12529 - 283 - 1587
    assert int(label.attrib["vertsize"]) == 920


def test_legacy_diagram_print_supplies_the_missing_label_without_rewriting_saved_text():
    from app.services.artifacts import document_properties
    from app.services.document_studio import hangul_layout

    legacy = diagram().replace(
        "<t/></run></p>",
        '<t/></run><linesegarray><lineseg vertpos="0" vertsize="1587" '
        'horzsize="1587" flags="393216"/></linesegarray></p>',
    )
    other = package(legacy)
    assert hangul_layout.print_source(other) == other
    original = document_properties.hangul(other, b'<version application="Studio"/>')
    printed = hangul_layout.print_source(original)
    assert hangul_layout.print_source(printed) == printed
    source, before = hangul.section(original)
    output, after = hangul.section(printed)
    assert before == after
    assert list(source.itertext()) == list(output.itertext())
    assert len(source.findall(".//{*}lineseg")) == 1
    assert len(output.findall(".//{*}lineseg")) == 2


TAB = f"""
<p><run><tbl><sz width="12756" height="5600"/><pos treatAsChar="1"/>
<tr><tc><subList vertAlign="CENTER"><p><run><polygon>
  <curSz width="12529" height="1644"/><pos treatAsChar="1"/>
  <drawText><textMargin left="85" right="85" top="0" bottom="0"/>
  <subList vertAlign="CENTER">{TEXT}</subList></drawText>
</polygon><t/></run></p></subList><cellSz width="12756" height="1644"/>
<cellSpan rowSpan="1"/></tc></tr>
<tr><tc><subList>{TEXT}</subList><cellSz width="12756" height="3956"/>
<cellSpan rowSpan="1"/></tc></tr></tbl></run></p>
"""


@pytest.mark.parametrize("legacy", [False, True])
def test_inline_polygon_label_is_measured_before_the_following_row(legacy):
    from app.services.artifacts import document_properties
    from app.services.document_studio import hangul_layout

    raw = package(TAB)
    assert hangul_layout.print_source(raw) == raw
    source = document_properties.hangul(raw, b'<version application="Studio"/>')
    fixed = hangul_layout.print_source(source) if legacy else authored.inspect(source, "hwpx")[0]
    original, parts = hangul.section(source)
    output, result = hangul.section(fixed)
    assert parts == result
    assert list(original.itertext()) == list(output.itertext())
    assert original.find(".//{*}lineseg") is None
    (label,) = output.findall(".//{*}lineseg")
    assert output.find(".//{*}drawText//{*}lineseg") is label
    assert label.get("vertsize") == "920"
    assert label.get("horzsize") == str(12529 - 170)
    assert hangul_layout.print_source(fixed) == fixed


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('<curSz width="12529"', '<curSz width="900"'),
        ('<curSz width="12529" height="1644"', '<curSz width="12529" height="900"'),
        ('height="1644"/><pos treatAsChar="1"', 'height="1644"/><pos treatAsChar="0"'),
        ("운행 일정", "운행<lineBreak/>일정"),
        (TEXT, TEXT + TEXT),
        (TEXT, TEXT.replace("</p>", '<linesegarray><lineseg vertsize="711"/></linesegarray></p>')),
    ],
)
def test_tab_layout_preserves_wrapped_floating_or_measured_shapes(old, new):
    from app.services.artifacts import document_properties
    from app.services.document_studio import hangul_layout

    data = document_properties.hangul(
        package(TAB.replace(old, new)), b'<version application="Studio"/>'
    )
    assert hangul_layout.print_source(data) == data
