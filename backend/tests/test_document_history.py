"""What later requests of a chat hold of the files and lookups that earlier ones were sent."""

import base64
import hashlib
import json
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent_runtime.attachment_contract import MAX_IMAGES_PER_CALL, watch_document_hold
from app.agent_runtime.attachment_inputs import (
    AttachmentFile,
    AttachmentInputMiddleware,
    AttachmentInputs,
    ExtendedModelResponse,
    ModelRequest,
)
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.services.document_jobs import ExtractedText
from tests.test_attachment_inputs import _file, _human, _pdf, _png, _ref

SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _pinned(tmp_path: Any, name: str, mime: str, data: bytes) -> AttachmentFile:
    return replace(_file(tmp_path, name, mime, data), digest=hashlib.sha256(data).hexdigest())


class Chat:
    """Every ``send`` is the first request of a new run unless ``run`` continues one."""

    def __init__(self, *files: AttachmentFile, vision: bool = False, **inputs: Any) -> None:
        self.files = {file.id: file for file in files}
        self.asked_for: set[str] = set()
        self.vision, self.inputs = vision, inputs
        self.messages: list[Any] = []
        self.saved: dict[str, Any] = {}
        self.answer = "ok"
        self.receipts: list[dict[str, Any]] = []
        self.held: list[str] = []
        self.run: AttachmentInputMiddleware | None = None

    async def _load(self, ids: Any) -> dict[str, AttachmentFile]:
        self.asked_for |= set(ids)
        return {key: self.files[key] for key in ids if key in self.files}

    async def _receipt(self, evidence: list[dict[str, Any]]) -> None:
        self.receipts = evidence

    def ask(self, question: str, *refs: dict[str, str]) -> None:
        self.messages.append(_human(question, list(refs)))

    async def call(self, name: str, **args: Any) -> str:
        assert self.run
        tool = next(tool for tool in self.run.tools if tool.name == name)
        return await tool.ainvoke({"alias": "doc1", **args})

    async def look(self, name: str, **args: Any) -> str:
        """The model calls a document tool in the current run."""
        ident = f"call-{len(self.messages)}"
        result = await self.call(name, **args)
        call = {"id": ident, "name": name, "args": {"alias": "doc1", **args}}
        self.messages += [
            AIMessage(content="", tool_calls=[call]),
            ToolMessage(content=result, tool_call_id=ident, name=name),
        ]
        return result

    async def send(
        self,
        *,
        window: int = 64_000,
        again: bool = False,
        request: list[Any] | None = None,
        text_only: bool = False,
    ) -> list[str]:
        """The content of each message as the model gets it. A held question sends nothing."""
        if not again or self.run is None:
            inputs = AttachmentInputs(
                {}, self.vision, load=self._load, receipt=self._receipt, **self.inputs
            )
            self.run = AttachmentInputMiddleware(
                inputs, context_window=window, text_only_tools=text_only
            )
        seen: list[Any] = []

        async def handler(sent: ModelRequest) -> AIMessage:
            seen.extend(sent.messages)
            return AIMessage(content=self.answer)

        with watch_document_hold() as self.held:
            result = await self.run.awrap_model_call(
                ModelRequest(
                    model=FakeMessagesListChatModel(responses=[]),
                    messages=self.messages if request is None else request,
                    system_message=None,
                    tools=list(self.run.tools),
                    state={"messages": self.messages, **self.saved},  # type: ignore[typeddict-item]
                ),
                handler,
            )
        if isinstance(result, ExtendedModelResponse) and result.command:
            self.saved |= result.command.update  # type: ignore[operator]
        return [json.dumps(message.content, ensure_ascii=False) for message in seen]


def _lines(count: int, width: int = 40) -> str:
    return "\n".join(f"{number:05d} ".ljust(width, "가") for number in range(1, count + 1))


async def test_an_answered_page_of_a_file_that_was_not_read_whole_stays(tmp_path):
    pdf = _pinned(tmp_path, "scan.pdf", "application/pdf", _pdf("", "", ""))
    scans = {1: "OCR failed", 2: "BODY-TWO", 3: "BODY-THREE"}
    chat = Chat(pdf, recognize=AsyncMock(return_value=scans))
    chat.ask("2쪽을 읽어 줘", _ref(pdf, "pdf"))
    before = await chat.send()
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    after = await chat.send()
    assert "BODY-TWO" in before[0] and after[:1] == before
    chat.messages.append(AIMessage("답"))
    chat.ask("3쪽은?")
    last = await chat.send()
    assert last[:3] == after and "BODY-THREE" in last[-1]
    chat.messages.append(AIMessage("답"))
    chat.ask("1쪽은?")
    assert "OCR failed" not in str(await chat.send()) and not chat.held


async def test_a_page_that_the_first_recognition_left_out_stays(tmp_path):
    pdf = _pinned(tmp_path, "scan.pdf", "application/pdf", _pdf(*[""] * 30))

    async def recognize(_key: str, _path: Any, _digest: str, page: int | None) -> dict[int, str]:
        read = {*range(1, 8), page or 8}
        return {n: f"BODY-{n}." if n in read else "OCR limit reached" for n in range(1, 31)}

    chat = Chat(pdf, recognize=recognize)
    sent: list[str] = []
    for question, body in (("20쪽을 읽어 줘", "BODY-20."), ("25쪽은?", "BODY-25."), ("고마워", "")):
        chat.ask(question, *([] if sent else [_ref(pdf, "pdf")]))
        now = await chat.send()
        assert now[: len(sent)] == sent and body in now[-1]
        sent = now
        chat.messages.append(AIMessage("답"))
        sent.append(json.dumps("답", ensure_ascii=False))


@pytest.mark.parametrize("kind", ["file", "artifact", "attachment"])
async def test_another_page_of_a_file_that_was_sent_in_part_is_answered(tmp_path, kind):
    pages = ("PAGE-ONE " + "word " * 700, "PAGE-TWO " + "word " * 700 + "END-TWO")
    pdf = _pinned(tmp_path, "a.pdf", "application/pdf", _pdf(*pages))
    chosen = _ref(pdf, "pdf") | {"document_kind": kind}
    chat = Chat(pdf)
    chat.ask("1쪽만 알려 줘", chosen)
    assert "PAGE-ONE" in str(await chat.send()) and not chat.held
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    before = await chat.send()
    chat.messages.append(AIMessage("답"))
    chat.ask("2쪽만 알려 줘", chosen)
    after = await chat.send()
    assert not chat.held and after[: len(before)] == before
    assert "PAGE-TWO" in after[-1] and "END-TWO" in after[-1]
    chat.messages.append(AIMessage("답"))
    chat.ask("전체를 요약해 줘", chosen)
    assert await chat.send() == [] and chat.held


async def test_a_page_of_an_attached_file_does_not_stand_for_the_whole_file(tmp_path):
    pages = ("ONE " + "word " * 700, "TWO " + "word " * 700, "THREE " + "word " * 700 + "THE-END")
    pdf = _pinned(tmp_path, "a.pdf", "application/pdf", _pdf(*pages))
    chat = Chat(pdf)
    chat.ask("1쪽만 알려 줘", _ref(pdf, "pdf") | {"document_kind": "file"})
    await chat.send()
    sent: list[str] = []
    for question, refs in (
        ("고마워", []),
        ("2쪽만 알려 줘", [_ref(pdf, "pdf")]),
        ("전체를 요약해 줘", [_ref(pdf, "pdf")]),
    ):
        chat.messages.append(AIMessage("답"))
        chat.ask(question, *refs)
        now = await chat.send()
        assert not chat.held and now[: len(sent)] == sent
        assert ("THE-END" in now[-1]) is question.startswith("전체")
        sent = now


async def test_a_copy_of_a_file_that_was_cut_is_held_as_well(tmp_path):
    pages = [f"PAGE-{number} " + "word " * 2_000 for number in range(1, 5)]
    first = _pinned(tmp_path, "a.pdf", "application/pdf", _pdf(*pages))
    copy = replace(first, id=str(uuid4()))
    chat = Chat(first, copy)
    for file in (first, copy):
        chat.ask("전체를 요약해 줘", _ref(file, "pdf"))
        assert await chat.send(window=32_000) == [] and "일부만" in chat.held[0]
        chat.messages.append(AIMessage("보류"))
    chat.ask("2쪽만 알려 줘", _ref(copy, "pdf"))
    assert "PAGE-2" in (await chat.send(window=32_000))[-1] and not chat.held


@pytest.mark.parametrize("window", [16_000, 32_000, 64_000])
@pytest.mark.parametrize("count", [1, 2])
async def test_a_page_is_answered_after_the_files_did_not_fit(tmp_path, window, count):
    words = window * 9 // 10 // 5 // count
    pages = [f"PAGE-{number} " + "word " * (words // 4) + f"END-{number}" for number in range(1, 6)]
    files = [
        _pinned(tmp_path, f"{n}.pdf", "application/pdf", _pdf(f"FILE-{n}", *pages))
        for n in range(count)
    ]
    chat = Chat(*files)
    chat.ask("전체를 요약해 줘", *[_ref(file, "pdf") for file in files])
    assert await chat.send(window=window) == [] and "필요한 쪽을 지정" in chat.held[0]
    for page in (3, 4):
        chat.messages.append(AIMessage("답"))
        chat.ask(f"{page}쪽만 알려 줘", _ref(files[0], "pdf"))
        now = await chat.send(window=window)
        assert not chat.held and f"END-{page - 1}" in now[-1]
        assert await chat.send(again=True) == now


@pytest.mark.parametrize("form", ["pdf", "text"])
async def test_a_file_that_is_attached_after_it_was_only_named_is_sent_whole(tmp_path, form):
    if form == "pdf":
        pages = ("ONE " + "word " * 700, "TWO " + "word " * 700 + "THE-END")
        file = _pinned(tmp_path, "a.pdf", "application/pdf", _pdf(*pages))
    else:
        file = _pinned(tmp_path, "a.txt", "text/plain", f"{_lines(400)}\nTHE-END".encode())
    chat = Chat(file)
    chat.ask("1쪽만 알려 줘", _ref(file, form) | {"document_kind": "file"})
    await chat.send()
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert "THE-END" not in str(await chat.send()) and not chat.held
    chat.messages.append(AIMessage("답"))
    chat.ask("전체를 요약해 줘", _ref(file, form))
    whole = await chat.send()
    assert not chat.held and whole[-1].count("THE-END") == 1
    chat.messages.append(AIMessage("답"))
    chat.ask("다시 봐 줘", _ref(file, form))
    again = await chat.send()
    assert not chat.held and again[: len(whole)] == whole
    assert "supplied above" in again[-1] and "THE-END" not in again[-1]


@pytest.mark.parametrize("chosen", [True, False])
async def test_the_part_of_a_file_that_the_person_chose_stays(tmp_path, chosen):
    word = _file(tmp_path, "partial.docx", WORD, b"test")
    text = ExtractedText("PARTIAL-669")
    text.partial = True
    chat = Chat(word, parse=AsyncMock(return_value=text))
    chat.ask("읽어 줘", _ref(word, "document"))
    assert await chat.send() == [] and chat.held
    chat.messages.append(AIMessage("보류"))
    block = "[첨부 파일: partial.docx]\n```\nPARTIAL-669\n```"
    digest = hashlib.sha256(block.encode()).hexdigest() if chosen else "0" * 64
    chat.ask("읽힌 범위만 써 줘", {**_ref(word, "document"), "approved_block": digest})
    before = await chat.send()
    assert bool(chat.held) is not chosen
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    after = await chat.send()
    assert "PARTIAL-669" not in after[0]
    assert ("PARTIAL-669" in after[2]) is chosen
    assert not chosen or after[:3] == before


async def test_every_lookup_is_repeated_in_a_later_run(tmp_path, monkeypatch):
    from app.agent_runtime import document_tools

    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    pixels = base64.b64encode(_png()).decode()
    monkeypatch.setattr(document_tools, "sheet_range", lambda *args: f"{args[1]} CELLS")
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    chat = Chat(
        book,
        vision=True,
        parse=AsyncMock(return_value=_lines(400)),
        figure=AsyncMock(return_value=pixels),
    )
    chat.ask("표를 봐 줘", _ref(book, "document"))
    await chat.send()
    await chat.look("inspect_document")
    await chat.look("read_document", first=300, last=310)
    await chat.look("read_sheet", sheet="1월", address="A1:C3")
    await chat.look("render_figure", number=1, region="center")
    before = await chat.send(again=True)
    assert "book.xlsx" in before[2] and "00305" in before[4]
    assert "1월 CELLS" in before[6] and pixels in before[8]
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert (await chat.send())[: len(before)] == before


async def test_a_lookup_uses_the_arguments_of_the_chat_not_the_masked_ones(tmp_path, monkeypatch):
    from app.agent_runtime import document_tools

    book = _pinned(tmp_path, "book.xlsx", SHEET, b"xlsx")
    monkeypatch.setattr(document_tools, "sheet_range", lambda *args: f"{args[1]} CELLS")
    monkeypatch.setattr("app.config.settings.document_parse_formats", "xlsx")
    chat = Chat(book, parse=AsyncMock(return_value="표"))
    chat.ask("표를 봐 줘", _ref(book, "document"))
    await chat.send()
    await chat.look("read_sheet", sheet="명단", address="A1:C3")
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    masked = chat.messages[1].model_copy(deep=True)
    masked.tool_calls[0]["args"]["sheet"] = "[이름]"
    sent = await chat.send(request=[chat.messages[0], masked, *chat.messages[2:]])
    assert "명단 CELLS" in sent[2]


async def test_a_result_name_reads_no_file_that_is_not_in_the_chat(tmp_path):
    mine = _file(tmp_path, "mine.txt", "text/plain", b"MINE")
    other = _file(tmp_path, "other.txt", "text/plain", b"NOT-FOR-THIS-CHAT")
    chat, elsewhere = Chat(mine, other), Chat(other)
    elsewhere.ask("읽어 줘", _ref(other, "text"))
    await elsewhere.send()
    await elsewhere.look("read_document", first=1, last=1)
    chat.ask("읽어 줘", _ref(mine, "text"))
    chat.messages += elsewhere.messages[1:]
    chat.ask("고마워")
    sent = await chat.send()
    assert "NOT-FOR-THIS-CHAT" not in str(sent) and "document result unavailable" in sent[2]
    assert chat.asked_for == {mine.id}


async def test_a_result_that_an_older_release_saved_keeps_only_its_name(tmp_path):
    old = "document-result-" + "0123456789abcdef" * 2
    word = _file(tmp_path, "a.docx", WORD, b"docx")
    chat = Chat(word, parse=AsyncMock(return_value=_lines(400)))
    chat.ask("읽어 줘", _ref(word, "document"))
    call = {"id": "old", "name": "read_document", "args": {"alias": "doc1", "first": 9, "last": 9}}
    chat.messages += [
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(content=old, tool_call_id="old", name="read_document"),
        AIMessage("답"),
    ]
    chat.ask("고마워")
    assert (await chat.send())[2] == json.dumps(old)


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_the_texts_around_a_file_pass_the_checks_of_a_protected_chat(tmp_path, action):
    policy = GatePolicy(uuid4(), "enforce", action=action, surface="web_chat")
    names: list[str] = []
    files = [
        _file(tmp_path, f"note-{n}.txt", "text/plain", _lines(300).encode()) for n in range(40)
    ]
    chat = Chat(*files)
    for file in files:
        chat.messages.clear()
        chat.ask("읽어 줘", _ref(file, "text"), _ref(files[0], "text"))
        blocks = json.loads((await chat.send())[0])
        names.append(await chat.look("read_document", first=100, last=140))
        guide = blocks[1]["text"]
        assert guide.startswith("[Files of this message: [doc1] note-")
        assert await inspect_text(policy, guide) == guide
    for name in names:
        assert await inspect_text(policy, name) == name


async def test_a_long_range_of_the_attached_pdf_does_not_hold_the_answer(tmp_path):
    pdf = _pinned(tmp_path, "long.pdf", "application/pdf", _pdf(*["A" * 1500] * 10))
    chat = Chat(pdf)
    chat.ask("요약해 줘", _ref(pdf, "pdf"))
    await chat.send()
    await chat.look("read_document", first=1, last=10)
    assert "(partial)" in (await chat.send(again=True))[2] and not chat.held


async def test_reading_on_in_a_full_request_changes_it_only_now_and_then(tmp_path):
    word = _file(tmp_path, "a.docx", WORD, b"docx")
    chat = Chat(word, parse=AsyncMock(return_value=_lines(8_000)))
    chat.ask("처음부터 읽어 줘", _ref(word, "document"))
    before = await chat.send(window=40_000)
    changed = 0
    for step in range(24):
        await chat.look("read_document", first=1 + 60 * step, last=60 + 60 * step)
        now = await chat.send(again=True)
        assert f"{60 * step + 1:05d}" in now[-1] and "left out" not in now[-1]
        changed += now[: len(before)] != before
        before = now
    assert 0 < changed <= 8 and "[doc1: left out to make room for newer files" in before[2]
    assert not chat.held


async def test_what_a_question_brought_is_cut_at_the_same_place(tmp_path):
    note = _file(tmp_path, "long.txt", "text/plain", _lines(1_000).encode())
    chat = Chat(note)
    chat.ask("읽어 줘", _ref(note, "text"))
    before = await chat.send(window=40_000)
    changed = 0
    for step in range(8):
        chat.messages += [
            AIMessage("", tool_calls=[{"id": f"t{step}", "name": "search", "args": {}}]),
            ToolMessage("결과 " * 200, tool_call_id=f"t{step}", name="search"),
        ]
        now = await chat.send(again=True)
        changed += now[0] != before[0]
        before = now
    assert "(partial)" in before[0] and "00500" in before[0]
    assert changed <= 1


async def test_a_file_that_was_left_out_and_is_sent_again(tmp_path):
    old = _pinned(tmp_path, "old.txt", "text/plain", b"OLD-BODY\n" + _lines(500).encode())
    new = _pinned(tmp_path, "new.txt", "text/plain", b"NEW-BODY\n" + _lines(500).encode())
    chat = Chat(old, new)
    for question, file in (("하나", old), ("둘", new), ("하나를 다시", old)):
        chat.ask(question, _ref(file, "text"))
        sent = await chat.send(window=40_000)
        assert f"{file.filename.split('.')[0].upper()}-BODY" in sent[-1]
        assert "(partial)" not in sent[-1] and not chat.held
        chat.messages.append(AIMessage("답"))
    assert "OLD-BODY" not in sent[0] and "[doc1: left out" in sent[0]
    chat.ask("고마워")
    assert (await chat.send(window=40_000))[: len(sent)] == sent


async def test_the_files_of_one_question_stay_when_they_do_not_fit_together(tmp_path):
    names = ("old", "left", "right")
    old, left, right = (
        _file(tmp_path, f"{name}.txt", "text/plain", f"{name}-BODY\n{_lines(700)}".encode())
        for name in names
    )
    chat = Chat(old, left, right)
    chat.ask("하나", _ref(old, "text"))
    assert "(partial)" not in (await chat.send(window=40_000))[0]
    chat.messages.append(AIMessage("답"))
    chat.ask("둘을 비교해 줘", _ref(left, "text"), _ref(right, "text"))
    sent = await chat.send(window=40_000)
    assert "[doc1: left out" in sent[0] and "left out" not in sent[-1]
    assert "left-BODY" in sent[-1] and "right-BODY" in sent[-1]
    assert sent[-1].count("(partial)") == 2


async def test_a_file_from_another_chat_and_the_loss_of_its_permission(tmp_path):
    pages = [f"BODY-{page} " + "A" * 1500 for page in range(1, 9)]
    shared = _pinned(tmp_path, "shared.pdf", "application/pdf", _pdf(*pages))
    mine = _file(tmp_path, "mine.txt", "text/plain", b"MINE")
    chat = Chat(shared, mine)
    chat.ask("3쪽을 요약해 줘", {**_ref(shared, "pdf"), "document_kind": "file"})
    before = await chat.send()
    await chat.look("read_document", first=5, last=5)
    chat.messages.append(AIMessage("답"))
    chat.ask("6쪽도 요약하고 이 파일도 읽어 줘", _ref(mine, "text"))
    after = await chat.send()
    assert after[:1] == before and "BODY-3" in before[0] and "BODY-5" in after[2]
    assert "BODY-6" in after[-1] and "MINE" in after[-1] and "[doc2] mine.txt" in after[-1]
    assert [item["page"] for item in chat.receipts] == [None, 6]

    del chat.files[shared.id]
    lost = str(await chat.send())
    assert "BODY-" not in lost and "shared.pdf" not in lost and "사용할 수 없는 자료" in lost
    assert "[doc2] mine.txt" in lost


async def test_the_pictures_of_pages_leave_four_at_a_time(tmp_path):
    pdf = _pinned(tmp_path, "book.pdf", "application/pdf", _pdf(*["page"] * 20))
    pixels = base64.b64encode(_png()).decode()
    chat = Chat(pdf, vision=True, render=AsyncMock(return_value=pixels))
    chat.ask("그림을 봐 줘", _ref(pdf, "pdf"))
    before = await chat.send()
    shown, changed = [], []
    for page in range(1, 13):
        await chat.look("render_page", page=page)
        now = await chat.send(again=True)
        assert pixels in now[-1]
        shown.append(sum(pixels in message for message in now))
        changed += [page] if now[: len(before)] != before else []
        before = now
    assert shown == [1, 2, 3, 4, 5, 6, 7, 8, 5, 6, 7, 8] and changed == [MAX_IMAGES_PER_CALL + 1]
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    assert (await chat.send())[: len(before)] == before


async def test_an_image_that_was_left_out_and_is_sent_again(tmp_path):
    images = [_pinned(tmp_path, f"{n}.png", "image/png", _png((n + 1, 1))) for n in range(9)]
    chat = Chat(*images, vision=True)
    for number, image in enumerate([*images, images[0], images[8]]):
        chat.ask(f"{number}번째", _ref(image, "image"))
        sent = await chat.send()
        assert not chat.held
        chat.messages.append(AIMessage("답"))
    shown = ["base64" in message for message in sent[::2]]
    assert shown == [False] * 4 + [True] * 6 + [False]
    assert "[doc9: supplied above]" in sent[-1]


async def test_a_file_that_comes_after_a_summary_gets_the_next_number(tmp_path):
    files = [_file(tmp_path, f"{n}.txt", "text/plain", b"BODY") for n in range(3)]
    chat = Chat(*files)
    for number, file in enumerate(files):
        chat.ask(f"{number}번째", _ref(file, "text"))
        chat.messages.append(AIMessage("답"))
    chat.messages.pop()
    summary = HumanMessage("요약", additional_kwargs={"lc_source": "summarization"})
    sent = await chat.send(request=[summary, *chat.messages[-1:]])
    assert "[doc3] 2.txt" in sent[-1] and sent[0] == json.dumps("요약", ensure_ascii=False)


async def test_what_was_read_stays_when_the_turn_of_its_file_was_summarized(tmp_path):
    note = _pinned(tmp_path, "note.txt", "text/plain", b"BODY-1\nBODY-2\n")
    chat = Chat(note)
    chat.ask("읽어 줘", _ref(note, "text"))
    await chat.send()
    await chat.look("read_document", first=2, last=2)
    chat.messages.append(AIMessage("답"))
    chat.ask("고마워")
    summary = HumanMessage("요약", additional_kwargs={"lc_source": "summarization"})
    request = [summary, *chat.messages[1:]]
    sent = await chat.send(request=request)
    assert "BODY-2" in sent[2] and "BODY-1" not in str(sent)

    chat.files.clear()
    assert "document result unavailable" in (await chat.send(again=True, request=request))[2]
