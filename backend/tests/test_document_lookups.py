"""Lookups that fail, repeat or grow old: the run goes on and the chat keeps what it was sent."""

import asyncio
import base64
import subprocess
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent_runtime import document_tools
from app.agent_runtime.document_tools import FoldedLines, matching_lines, result_file
from app.services.document_jobs import ExtractedText
from tests.test_attachment_inputs import _pdf, _png, _ref
from tests.test_document_history import SHEET, WORD, Chat, _lines, _pinned

LOST = '"[document result unavailable]"'
PIXELS = base64.b64encode(_png()).decode()


def _summary() -> HumanMessage:
    return HumanMessage("요약", additional_kwargs={"lc_source": "summarization"})


async def test_an_office_file_of_a_summarized_turn_is_read_when_it_is_asked_for(tmp_path):
    word = _pinned(tmp_path, "a.docx", WORD, b"docx")
    parse = AsyncMock(return_value=_lines(400))
    chat = Chat(word, parse=parse)
    chat.ask("읽어 줘", _ref(word, "document"))
    chat.messages.append(AIMessage("답"))
    chat.ask("앞부분을 다시 보여 줘")
    await chat.send(request=[_summary(), chat.messages[-1]])
    assert not parse.await_count

    assert result_file(await chat.look("read_document", first=100, last=103)) == word.id
    sent = await chat.send(again=True, request=[_summary(), *chat.messages[2:]])
    assert "00102" in sent[-1] and "[doc1:L100–L103]" in sent[-1]
    assert parse.await_count == 1


@pytest.mark.parametrize("text", [ExtractedText("일부"), ValueError("worker"), TimeoutError()])
async def test_an_office_file_that_cannot_be_read_whole_is_not_read_in_part(tmp_path, text):
    if isinstance(text, ExtractedText):
        text.partial = True
    word = _pinned(tmp_path, "a.docx", WORD, b"docx")
    chat = Chat(word, parse=AsyncMock(side_effect=[text]))
    chat.ask("읽어 줘", _ref(word, "document"))
    chat.messages.append(AIMessage("답"))
    chat.ask("다시 보여 줘")
    await chat.send(request=[_summary(), chat.messages[-1]])
    assert "Document unavailable" in await chat.call("read_document", first=1, last=1)


async def test_a_lookup_that_fails_tells_the_model_and_the_run_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    sheet = AsyncMock()
    monkeypatch.setattr(document_tools, "sheet_range", lambda *args: sheet.fail(*args))
    sheet.fail = lambda *_: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "node"))
    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    pdf = _pinned(tmp_path, "a.pdf", "application/pdf", _pdf("BODY"))
    image = _pinned(tmp_path, "a.png", "image/png", _png())
    render = AsyncMock(side_effect=RuntimeError("worker"))
    chat = Chat(book, pdf, image, vision=True, parse=AsyncMock(return_value="표"), render=render)
    chat.ask("봐 줘", _ref(book, "document"), _ref(pdf, "pdf"), _ref(image, "image"))
    await chat.send()

    said = await chat.call("read_sheet", sheet="없는 시트", address="A1:B2")
    assert "sheet name" in said
    assert "Page unavailable" in await chat.call("render_page", alias="doc2", page=9)
    for args in (
        {"alias": "doc3", "first": 1, "last": 1},
        {"alias": "doc9", "first": 1, "last": 1},
    ):
        assert "Document unavailable" in await chat.call("read_document", **args)
    render.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await chat.call("render_page", alias="doc2", page=1)


@pytest.mark.parametrize("kind", ["text", "pdf"])
@pytest.mark.parametrize("summarized", [False, True])
async def test_a_file_that_is_no_longer_on_the_disk(tmp_path, kind, summarized):
    data, mime = (_pdf("BODY-1", "BODY-2"), "application/pdf")
    if kind == "text":
        data, mime = b"BODY-1\nBODY-2\n", "text/plain"
    file = _pinned(tmp_path, f"note.{kind}", mime, data)

    async def recognize(_key: str, path: Any, *_: Any) -> dict[int, str]:
        path.read_bytes()
        return {}

    chat = Chat(file, recognize=recognize)
    chat.ask("읽어 줘", _ref(file, kind))
    await chat.send()
    await chat.look("read_document", first=2, last=2)
    chat.messages.append(AIMessage("답"))
    file.path.unlink()
    for question in ("고마워", "이어서 해 줘"):
        chat.ask(question)
        sent = await chat.send(
            request=[_summary(), *chat.messages[1:]] if summarized else chat.messages
        )
        assert sent[2] == LOST and "BODY" not in str(sent) and not chat.held
        chat.messages.append(AIMessage("답"))


async def test_a_file_that_changed_after_its_turn_was_summarized(tmp_path):
    note = _pinned(tmp_path, "note.txt", "text/plain", b"BODY-1\nBODY-2\n")
    chat = Chat(note)
    chat.ask("읽어 줘", _ref(note, "text"))
    await chat.send()
    await chat.look("read_document", first=2, last=2)
    chat.messages.append(AIMessage("답"))
    note.path.write_bytes(b"BODY-3\nBODY-4\n")
    chat.ask("고마워")
    sent = await chat.send(request=[_summary(), *chat.messages[1:]])
    assert sent[2] == LOST and "BODY" not in str(sent)


async def test_a_replaced_version_is_read_only_when_the_question_names_it(tmp_path):
    first, second = (_pinned(tmp_path, f"{n}.docx", WORD, n.encode()) for n in ("v1", "v2"))
    parsed: list[str] = []

    async def parse(key: str, *_: Any) -> str:
        parsed.append(key)
        return "OLD-1\nOLD-2" if key == first.id else "NEW-1\nNEW-2"

    def named(file: Any) -> dict[str, str]:
        return {**_ref(file, "document"), "document_kind": "artifact"}

    chat = Chat(first, second, parse=parse)
    chat.ask("읽어 줘", named(first))
    await chat.send()
    await chat.look("read_document", first=1, last=2)
    chat.messages.append(AIMessage("답"))
    chat.files[first.id] = replace(first, superseded=True)
    chat.ask("새 버전도 읽어 줘", named(second))
    parsed.clear()
    sent = await chat.send()
    assert sent[2] == LOST and "OLD" not in str(sent) and "NEW-1" in sent[-1]
    assert parsed == [second.id]
    assert "Document unavailable" in await chat.call("read_document", first=1, last=2)
    chat.messages.append(AIMessage("답"))

    chat.ask("예전 버전을 다시 읽어 줘", named(first))
    assert "OLD-1" in (await chat.send())[-1]
    assert result_file(await chat.look("read_document", first=1, last=1)) == first.id


async def test_what_left_is_not_looked_up_again(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    looks: list[str] = []
    monkeypatch.setattr(
        document_tools, "sheet_range", lambda *args: looks.append(args[2]) or "CELL " * 600
    )
    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    chat = Chat(book, parse=AsyncMock(return_value="표"))
    chat.ask("표를 봐 줘", _ref(book, "document"))
    before = await chat.send(window=40_000)
    for row in range(1, 25):
        await chat.look("read_sheet", sheet="1월", address=f"A{row}:C{row}")
        before = await chat.send(again=True)
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    looks.clear()
    after = await chat.send(window=40_000)
    shown = sum("CELL" in message for message in before)
    assert after[: len(before)] == before and 0 < shown < 24 and len(looks) == shown
    await chat.send(again=True)
    assert len(looks) == shown


async def test_hundreds_of_lookups_are_repeated_once_in_a_run(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    looks: list[str] = []
    monkeypatch.setattr(document_tools, "sheet_range", lambda *args: looks.append(args[2]) or "C")
    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    chat = Chat(book, parse=AsyncMock(return_value="표"))
    chat.ask("표를 봐 줘", _ref(book, "document"))
    await chat.send(window=1_000_000)
    for row in range(1, 301):
        await chat.look("read_sheet", sheet="1월", address=f"A{row}:C{row}")
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    looks.clear()
    await chat.send(window=1_000_000)
    assert len(looks) == 300
    await chat.send(again=True)
    assert len(looks) == 300


async def test_a_picture_that_could_not_be_drawn_again_changes_its_place_once(tmp_path):
    pdf = _pinned(tmp_path, "book.pdf", "application/pdf", _pdf(*["page"] * 3))
    render = AsyncMock(return_value=PIXELS)
    chat = Chat(pdf, vision=True, render=render)
    chat.ask("그림을 봐 줘", _ref(pdf, "pdf"))
    await chat.send()
    await chat.look("render_page", page=1)
    assert PIXELS in (await chat.send(again=True))[2]
    chat.messages.append(AIMessage("답"))
    chat.ask("하나")
    render.side_effect = TimeoutError()
    failed = await chat.send()
    assert failed[2] == LOST
    render.side_effect = None
    assert await chat.send(again=True) == failed
    chat.messages.append(AIMessage("답"))
    chat.ask("둘")
    assert (await chat.send())[: len(failed)] == failed


async def test_pictures_are_not_drawn_again_once_the_chat_may_not_send_them(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    pdf = _pinned(tmp_path, "book.pdf", "application/pdf", _pdf("page"))
    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    text = ExtractedText("표")
    render, figure = AsyncMock(return_value=PIXELS), AsyncMock(return_value=PIXELS)
    chat = Chat(
        pdf, book, vision=True, parse=AsyncMock(return_value=text), render=render, figure=figure
    )
    chat.ask("그림을 봐 줘", _ref(pdf, "pdf"), _ref(book, "document"))
    await chat.send()
    await chat.look("render_page", page=1)
    await chat.look("render_figure", alias="doc2", number=1)
    assert sum(PIXELS in message for message in await chat.send(again=True)) == 2
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    render.reset_mock()
    figure.reset_mock()

    sent = await chat.send(text_only=True)
    assert sent[2] == sent[4] == LOST and PIXELS not in str(sent)
    assert not render.await_count and not figure.await_count
    text.partial = True
    sent = await chat.send()
    assert PIXELS in sent[2] and sent[4] == LOST and not figure.await_count
    chat.vision = False
    assert PIXELS not in str(await chat.send())
    chat.vision, text.partial = True, False
    sent = await chat.send()
    assert PIXELS in sent[2] and PIXELS in sent[4]


async def test_a_file_that_left_never_comes_back(tmp_path):
    note = _pinned(tmp_path, "note.txt", "text/plain", b"NOTE\n" + _lines(680).encode())
    word = _pinned(tmp_path, "a.docx", WORD, b"docx")
    chat = Chat(note, word, parse=AsyncMock(return_value=_lines(40)))
    chat.ask("하나", _ref(note, "text"))
    assert "NOTE" in (await chat.send(window=40_000))[0]
    chat.messages += [AIMessage("답 " * 4_000)]
    chat.ask("둘", _ref(word, "document"))
    left = await chat.send(window=40_000)
    assert "[doc1: left out" in left[0]
    for question, window in (("셋", 40_000), ("넷", 1_000_000)):
        chat.messages.append(AIMessage("답"))
        chat.ask(question)
        assert (await chat.send(window=window))[:3] == left


async def test_the_last_files_stay_through_questions_without_files(tmp_path):
    note = _pinned(tmp_path, "note.txt", "text/plain", b"NOTE\n" + _lines(4_000).encode())
    chat = Chat(note)
    chat.ask("읽어 줘", _ref(note, "text"))
    sent = await chat.send(window=40_000)
    assert "NOTE" in sent[0] and "(partial)" in sent[0]
    for question in ("고마워", "이어서 해 줘"):
        chat.messages.append(AIMessage("답"))
        chat.ask(question)
        assert (await chat.send(window=40_000))[: len(sent)] == sent


async def test_image_descriptions_take_room_and_leave_as_files_do(tmp_path):
    images = [_pinned(tmp_path, f"{n}.png", "image/png", _png((n + 1, 1))) for n in range(5)]
    describe = AsyncMock(return_value="■" * 8_000)
    chat = Chat(*images, describe_image=describe)
    shown = []
    for number, image in enumerate(images):
        chat.ask(f"{number}번째", _ref(image, "image_description"))
        sent = await chat.send(window=40_000)
        shown.append([message.count("■") for message in sent[::2]])
        chat.messages.append(AIMessage("답"))
    full = 8_000
    assert shown[:3] == [[full], [full] * 2, [full] * 3]
    assert shown[3:] == [[0, *[full] * 3], [0, 0, *[full] * 3]]
    describe.reset_mock()
    chat.ask("고마워")
    assert (await chat.send(window=1_000_000))[: len(sent)] == sent
    assert describe.await_count == 3


async def test_an_answer_lists_its_own_sources_and_the_older_ones_it_cites(tmp_path):
    word = _pinned(tmp_path, "a.docx", WORD, b"docx")
    lines = [f"{n}번째 줄 " + "가" * 40 for n in range(1, 401)]
    for number, topic in ((50, "임차료"), (200, "광고비"), (350, "교육비")):
        lines[number - 1] = f"{topic} {number}"
    chat = Chat(word, parse=AsyncMock(return_value="\n".join(lines)))
    chat.ask("임차료를 알려 줘", _ref(word, "document"))
    await chat.send()
    await chat.look("read_document", first=300, last=302)
    await chat.send(again=True)
    assert [item["selection"] for item in chat.receipts] == ["L300–L302", "L40–L60"]
    chat.messages.append(AIMessage("답"))
    chat.ask("광고비는?")
    await chat.send()
    assert [item["selection"] for item in chat.receipts] == ["L190–L210"]
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    chat.answer = "[doc1:L300–L302] 그리고 [doc1:L40–L60]"
    await chat.send()
    listed = {item["selection"]: item.get("cited") for item in chat.receipts}
    assert listed == {"L190–L210": False, "L300–L302": True, "L40–L60": True}
    assert all(item["range_sha256"] and "past" not in item for item in chat.receipts)
    chat.answer = "[doc1:L1–L2]"
    await chat.send()
    assert chat.receipts[0]["unverified_citation"]


def test_lines_are_found_as_before_when_the_text_was_prepared():
    source = "\n".join(["Straße 광고비", "가" * 300, "광고비 임차료", "가" * 300, "임차료 광고비"])
    for question in ("광고비", "임차료와 광고비를 알려 줘", "STRASSE", "없는 말", ""):
        found = matching_lines(source, question, 400, FoldedLines.of(source))
        assert found == matching_lines(source, question, 400)
    assert matching_lines(source, "임차료 광고비", 100) == ("광고비 임차료", "L3–L3")
    assert matching_lines(source, "STRASSE", 100) == ("Straße 광고비", "L1–L1")
