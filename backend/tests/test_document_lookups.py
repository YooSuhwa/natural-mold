"""Lookups that fail, repeat or grow old: the run goes on and the chat keeps what it was sent."""

import asyncio
import base64
import subprocess
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent_runtime import document_tools
from app.agent_runtime.document_tools import FoldedLines, matching_lines, result_file
from app.schemas.conversation_graph_input import LEFT_OUT_FILES_CHANNEL, STEER_INPUT_MARKER
from app.services.document_jobs import ExtractedText
from tests.test_attachment_inputs import _pdf, _png, _ref
from tests.test_document_history import SHEET, WORD, Chat, _lines, _pinned

LOST = '"[document result unavailable]"'
LOOK_AGAIN = '"[document result unavailable. Look it up again if you need it]"'
PIXELS = base64.b64encode(_png()).decode()


@pytest.fixture(autouse=True)
def at_once(monkeypatch):
    monkeypatch.setattr(document_tools, "_LOOK_AGAIN_AFTER", 0)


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
    render.side_effect = OSError("Document worker stopped")
    render.reset_mock()
    failed = await chat.send()
    assert failed[2] == LOOK_AGAIN and render.await_count == 2
    render.side_effect = None
    assert await chat.send(again=True) == failed
    chat.messages.append(AIMessage("답"))
    chat.ask("둘")
    assert (await chat.send())[: len(failed)] == failed
    await chat.look("render_page", page=1)
    assert PIXELS in (await chat.send(again=True))[-1]


async def test_lookups_that_fail_while_a_worker_restarts_are_repeated_once_more(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    looks: list[str] = []
    failing: list[str] = []

    async def sheet(_file: Any, _sheet: str, address: str) -> str:
        looks.append(address)
        if address in failing:
            failing.remove(address)
            raise OSError("Document worker stopped")
        return f"CELL {address}"

    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    chat = Chat(book, parse=AsyncMock(return_value="표"), sheet=sheet)
    chat.ask("표를 봐 줘", _ref(book, "document"))
    await chat.send()
    for row in range(1, 11):
        await chat.look("read_sheet", sheet="1월", address=f"A{row}:B{row}")
    before = await chat.send(again=True)
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    looks.clear()
    failing.extend(f"A{row}:B{row}" for row in range(3, 11))
    assert (await chat.send())[: len(before)] == before
    assert len(looks) == 18 and not chat.saved


@pytest.mark.parametrize("error", [TimeoutError(), subprocess.TimeoutExpired("node", 15)])
async def test_a_worker_that_does_not_answer_in_time_is_not_asked_twice(
    tmp_path, monkeypatch, error
):
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    sheet, figure = AsyncMock(return_value="CELL"), AsyncMock(return_value=PIXELS)
    parse = AsyncMock(return_value="표")
    chat = Chat(book, vision=True, parse=parse, sheet=sheet, figure=figure)
    chat.ask("표를 봐 줘", _ref(book, "document"))
    await chat.send()
    await chat.look("read_sheet", sheet="1월", address="A1:B2")
    await chat.look("render_figure", number=1)
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    for worker in (sheet, figure):
        worker.reset_mock()
        worker.side_effect = error
    sent = await chat.send()
    assert sent[2] == sent[4] == LOOK_AGAIN
    assert sheet.await_count == figure.await_count == 1
    assert await chat.call("render_figure", number=1) == "Figure unavailable."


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


async def test_a_file_that_left_comes_back_only_for_a_model_that_takes_more(tmp_path):
    note = _pinned(tmp_path, "note.txt", "text/plain", b"NOTE\n" + _lines(680).encode())
    word = _pinned(tmp_path, "a.docx", WORD, b"docx")
    chat = Chat(note, word, parse=AsyncMock(return_value=_lines(40)))
    chat.ask("하나", _ref(note, "text"))
    assert "NOTE" in (await chat.send(window=40_000))[0]
    chat.messages += [AIMessage("답 " * 4_000)]
    chat.ask("둘", _ref(word, "document"))
    left = await chat.send(window=40_000)
    assert "[doc1: left out" in left[0]
    for question, window in (("셋", 40_000), ("넷", 39_000)):
        chat.messages.append(AIMessage("답"))
        chat.ask(question)
        assert (await chat.send(window=window))[:3] == left
    chat.messages.append(AIMessage("답"))
    chat.ask("큰 모델로 바꿨어")
    back = await chat.send(window=1_000_000)
    assert "NOTE" in back[0] and "left out" not in str(back) and not any(chat.saved.values())
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert (await chat.send(window=1_000_000))[: len(back)] == back
    assert "[doc1: left out" in (await chat.send(window=40_000))[0]


async def test_a_file_that_a_larger_model_does_not_take_either_is_tried_once(tmp_path):
    notes = [
        _pinned(tmp_path, f"{n}.txt", "text/plain", f"NOTE-{n}\n{_lines(680)}".encode())
        for n in range(3)
    ]
    chat = Chat(*notes)
    for number, note in enumerate(notes):
        chat.ask(f"{number}번째", _ref(note, "text"))
        small = await chat.send(window=40_000)
        chat.messages.append(AIMessage("답"))
    assert ["NOTE" in small[place] for place in (0, 2, 4)] == [False, False, True]
    chat.ask("큰 모델로 바꿨어")
    larger = await chat.send(window=80_000)
    assert ["NOTE" in larger[place] for place in (0, 2, 4)] == [False, True, True]
    assert [limit for limit, _ in chat.saved[LEFT_OUT_FILES_CHANNEL].values()] == [80_000]
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert (await chat.send(window=80_000))[: len(larger)] == larger


async def test_the_places_of_summarized_messages_are_not_kept(tmp_path):
    notes = [
        _pinned(tmp_path, f"{n}.txt", "text/plain", f"NOTE-{n}\n{_lines(680)}".encode())
        for n in range(4)
    ]
    chat = Chat(*notes)
    for number, note in enumerate(notes):
        chat.ask(f"{number}번째", _ref(note, "text"))
        chat.messages[-1].id = f"question-{number}"
        await chat.send(window=40_000)
        chat.messages.append(AIMessage("답", id=f"answer-{number}"))
    left = chat.saved[LEFT_OUT_FILES_CHANNEL]
    assert set(left) == {f"question-{n}:{notes[n].id}" for n in range(3)}
    chat.ask("고마워")
    sent = await chat.send(window=40_000, request=[_summary(), *chat.messages[4:]])
    assert "left out" in sent[1] and "NOTE-3" in sent[3]
    assert chat.saved[LEFT_OUT_FILES_CHANNEL] == {
        place: why for place, why in left.items() if place.startswith("question-2:")
    }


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
    assert (await chat.send(window=40_000))[: len(sent)] == sent
    assert describe.await_count == 3
    assert "".join(await chat.send(window=1_000_000)).count("■") == 5 * full


@pytest.mark.parametrize("window", [16_000, 32_000])
async def test_the_image_descriptions_of_one_question_share_the_room(tmp_path, window):
    images = [_pinned(tmp_path, f"{n}.png", "image/png", _png((n + 1, 1))) for n in range(8)]
    word = _pinned(tmp_path, "a.docx", WORD, b"docx")
    texts = ["짧은 설명", *["■" * 8_000] * 7]
    describe = AsyncMock(side_effect=lambda ref, _: texts[int(ref["filename"][0])])
    chat = Chat(*images, word, describe_image=describe, parse=AsyncMock(return_value=_lines(400)))
    chat.ask("모두 봐 줘", *[_ref(image, "image_description") for image in images])
    first = await chat.send(window=window)
    shown = first[0].split("[첨부 파일: ")[1:]
    sizes = [part.count("■") for part in shown]
    assert "짧은 설명]" in first[0] and first[0].count("…]") == 7
    assert max(sizes) - min(sizes[1:]) <= 1 and sizes[1] > 200 and sum(sizes) < window * 0.9
    chat.messages += [AIMessage("답 " * 1_000), HumanMessage("더 짧게", id="steer")]
    assert (await chat.send(again=True))[:1] == first
    chat.ask("이 문서도 읽어 줘", _ref(word, "document"))
    later = (await chat.send(window=window))[0].split("[첨부 파일: ")[1:]
    stays = [now == then for now, then in zip(later, shown, strict=True)]
    assert all(same or "생략했습니다" in now for same, now in zip(stays, later, strict=True))
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert (await chat.send(window=window))[0].split("[첨부 파일: ")[1:] == later
    whole = "".join(await chat.send(window=1_000_000))
    assert whole.count("■") == 7 * 8_000


async def test_image_descriptions_give_way_only_to_a_result_that_leaves_no_room(tmp_path):
    images = [_pinned(tmp_path, f"{n}.png", "image/png", _png((n + 1, 1))) for n in range(3)]
    chat = Chat(*images, describe_image=AsyncMock(return_value="■" * 8_000))
    chat.ask("비교해 줘", *[_ref(image, "image_description") for image in images])

    async def after(result: str) -> list[str]:
        ident = f"call-{len(chat.messages)}"
        call = {"id": ident, "name": "web_search", "args": {}}
        chat.messages += [
            AIMessage("", tool_calls=[call]),
            ToolMessage(result, tool_call_id=ident),
        ]
        return await chat.send(again=True)

    first = await chat.send(window=40_000)
    assert first[0].count("■") == 3 * 8_000
    assert (await after("가" * 8_000))[:1] == first
    shorter = await after("가" * 60_000)
    assert 0 < shorter[0].count("■") < 40_000 * 0.9 - 4_096 - 68_000 / 4
    assert shorter[0].count("…]") == 3
    assert (await after("짧은 결과"))[:1] == shorter[:1]
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert (await chat.send(window=40_000))[:1] == shorter[:1]


@pytest.mark.parametrize("window", [32_000, 64_000])
@pytest.mark.parametrize("length", [500, 1_500, 8_000])
@pytest.mark.parametrize("count", [1, 3])
async def test_files_next_to_image_descriptions_are_cut_at_the_same_place_in_every_call(
    tmp_path, window, length, count
):
    images = [_pinned(tmp_path, f"{n}.png", "image/png", _png((n + 1, 1))) for n in range(count)]
    texts = [
        _pinned(tmp_path, f"{n}.txt", "text/plain", f"{n}\n{_lines(1_000)}".encode())
        for n in range(2)
    ]
    chat = Chat(*images, *texts, describe_image=AsyncMock(return_value="■" * length))
    refs = [_ref(image, "image_description") for image in images]
    chat.ask("비교해 줘", *refs, *[_ref(file, "text") for file in texts])

    def answer(result: str) -> None:
        ident = f"call-{len(chat.messages)}"
        call = {"id": ident, "name": "search", "args": {}}
        chat.messages.append(AIMessage("", tool_calls=[call]))
        chat.messages.append(ToolMessage(result, tool_call_id=ident))

    first = await chat.send(window=window)
    assert first[0].count("가") > window * 0.1 and first[0].count("(partial)") == 2
    for number in range(1, 5):
        answer("결과 " * 60)
        await chat.look("read_document", alias=f"doc{count + 1}", first=900, last=900 + number)
        assert (await chat.send(again=True))[:1] == first
    answer("결과 " * (window // 4))
    later = await chat.send(again=True)
    assert 0 < later[0].count("가") < first[0].count("가")
    assert later[0].count("■") == first[0].count("■")


async def test_a_file_gets_the_little_room_that_a_long_chat_leaves(tmp_path):
    note = _pinned(tmp_path, "note.txt", "text/plain", _lines(1_000).encode())
    chat = Chat(note)
    chat.messages.append(AIMessage("답" * 33_000))
    chat.ask("읽어 줘", _ref(note, "text"))
    assert (await chat.send(window=16_000))[1].count("가") > 500


async def test_image_descriptions_without_any_room_are_left_out(tmp_path):
    images = [_pinned(tmp_path, f"{n}.png", "image/png", _png((n + 1, 1))) for n in range(8)]
    chat = Chat(*images, describe_image=AsyncMock(return_value="■" * 8_000))
    chat.messages.append(AIMessage("답 " * 26_000))
    chat.ask("모두 봐 줘", *[_ref(image, "image_description") for image in images])
    first = await chat.send(window=16_000)
    assert first[1].count("이미지 설명은 생략했습니다") == 8 and "■" not in first[1]
    assert await chat.send(again=True) == first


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


@pytest.mark.parametrize("kept", [1, 2])
async def test_a_citation_of_nothing_is_told_after_the_files_were_summarized(tmp_path, kept):
    """The request then holds no file, or only a lookup that the answer does not cite."""
    word = _pinned(tmp_path, "a.docx", WORD, b"docx")
    chat = Chat(word, parse=AsyncMock(return_value=_lines(400)))
    chat.ask("읽어 줘", _ref(word, "document"))
    await chat.send()
    await chat.look("read_document", first=100, last=101)
    await chat.send(again=True)
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    request = [_summary(), *chat.messages[-1 if kept == 1 else 1 :]]
    for answer, told in (
        ("근거 없는 답", []),
        ("[doc9:L1–L2]에 따르면", [{"unverified_citation": True}]),
    ):
        chat.receipts, chat.answer = [], answer
        await chat.send(request=request)
        assert [item for item in chat.receipts if item.pop("response_id")] == told
    chat.receipts, chat.answer = [], "[doc1:L100–L101]"
    await chat.send(request=request)
    assert [item.get("cited") for item in chat.receipts] == ([None] if kept == 1 else [True])


async def test_an_instruction_added_to_a_run_leaves_the_version_that_its_question_named(tmp_path):
    files = [_pinned(tmp_path, f"v{n}.docx", WORD, f"v{n}".encode()) for n in (1, 2)]
    chat = Chat(*files, parse=AsyncMock(return_value="OLD-1\nOLD-2"))
    first, second = ({**_ref(file, "document"), "document_kind": "artifact"} for file in files)
    chat.files = {file.id: replace(file, superseded=True) for file in files}
    chat.ask("이 버전을 읽어 줘", first)
    asked = await chat.send()
    await chat.look("read_document", first=1, last=1)
    before = await chat.send(again=True)
    assert before[:1] == asked
    chat.ask("이 버전도 봐 줘", second)
    chat.messages[-1].response_metadata = {STEER_INPUT_MARKER: True}
    after = await chat.send(again=True)
    assert after[: len(before)] == before and "OLD-1" in before[2] and "v2.docx" in after[-1]
    for alias, file in zip(("doc1", "doc2"), files, strict=True):
        assert (
            result_file(await chat.look("read_document", alias=alias, first=2, last=2)) == file.id
        )
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert "OLD" not in str(await chat.send())
    assert "Document unavailable" in await chat.call("read_document", first=1, last=1)


def test_lines_are_found_as_before_when_the_text_was_prepared():
    source = "\n".join(["Straße 광고비", "가" * 300, "광고비 임차료", "가" * 300, "임차료 광고비"])
    for question in ("광고비", "임차료와 광고비를 알려 줘", "STRASSE", "없는 말", ""):
        found = matching_lines(source, question, 400, FoldedLines.of(source))
        assert found == matching_lines(source, question, 400)
    assert matching_lines(source, "임차료 광고비", 100) == ("광고비 임차료", "L3–L3")
    assert matching_lines(source, "STRASSE", 100) == ("Straße 광고비", "L1–L1")
