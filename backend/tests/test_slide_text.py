import io
import zipfile
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.services.artifacts import office_checks, structured_edits

SLIDE = "ppt/slides/slide1.xml"


def deck(*, neighbor_x=920, alignment="l", transform="", extra="", autofit=True):
    def box(x, y, w, h):
        return (
            f'<p:spPr><a:xfrm {transform}><a:off x="{x * 9525}" y="{y * 9525}"/>'
            f'<a:ext cx="{w * 9525}" cy="{h * 9525}"/></a:xfrm></p:spPr>'
        )

    fit = "<a:spAutoFit/>" if autofit else ""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "ppt/presentation.xml",
            '<presentation><sldSz cx="12192000" cy="6858000"/></presentation>',
        )
        archive.writestr(
            SLIDE,
            '<p:sld xmlns:p="ppt" xmlns:a="art"><p:cSld><p:spTree><p:sp>'
            + box(62, 82, 322, 62)
            + '<p:txBody><a:bodyPr wrap="none" lIns="0" rIns="0" tIns="0" bIns="0">'
            + fit
            + f'</a:bodyPr><a:p><a:pPr algn="{alignment}"/>'
            + '<a:r><a:rPr sz="3000"/><a:t>8회 평균 예약률</a:t></a:r>'
            + extra
            + "</a:p></p:txBody></p:sp><p:sp>"
            + box(neighbor_x, 89, 100, 45)
            + "<p:txBody><a:p><a:r><a:t>유지</a:t></a:r></a:p></p:txBody></p:sp>"
            + "</p:spTree></p:cSld></p:sld>",
        )
    return out.getvalue()


def update(after):
    return structured_edits.Request(
        base_version_id=uuid4(),
        request_id=uuid4(),
        base_sha256="a" * 64,
        changes=[structured_edits.FieldEdit(index=0, before="8회 평균 예약률", after=after)],
    )


@pytest.mark.asyncio
async def test_single_line_title_can_grow_without_reformatting_or_skipping_reopen(monkeypatch):
    source = deck()
    after = "모의 예약률과 예상 매출"
    reopen = AsyncMock(side_effect=lambda *args: args[-1])
    monkeypatch.setattr(structured_edits.document_engine, "run", reopen)
    saved = await structured_edits.apply(Mock(extension="pptx"), source, update(after))
    expected = office_checks.read_package(source)
    expected[SLIDE] = expected[SLIDE].replace("8회 평균 예약률".encode(), after.encode())
    assert office_checks.read_package(saved) == expected
    reopen.assert_awaited_once_with("check", "pptx", "pptx", saved)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings",
    [
        {"neighbor_x": 402},
        {"alignment": "ctr"},
        {"transform": 'rot="1800000"'},
        {"extra": "<a:r><a:t>다른 글</a:t></a:r>"},
        {"autofit": False},
    ],
)
async def test_longer_text_requires_verified_space(monkeypatch, settings):
    reopen = AsyncMock()
    monkeypatch.setattr(structured_edits.document_engine, "run", reopen)
    for source, title in [
        (deck(**settings), "모의 예약률과 예상 매출"),
        (deck(), "제목이 너무 길어 다음 도형이나 슬라이드 밖으로 이어집니다" * 2),
    ]:
        with pytest.raises(HTTPException) as exc:
            await structured_edits.apply(Mock(extension="pptx"), source, update(title))
        assert exc.value.detail == "SLIDE_TEXT_OVERFLOW"
    reopen.assert_not_called()
