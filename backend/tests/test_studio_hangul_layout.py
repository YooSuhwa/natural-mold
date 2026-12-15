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
