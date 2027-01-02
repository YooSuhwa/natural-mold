"""A chat with files keeps every number, excerpt and lookup that the model was sent before."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from pptx import Presentation
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import document_tools
from app.agent_runtime.runtime.instructions import COMMON
from app.config import settings
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.message_attachment import MessageAttachment
from app.models.model import Model
from app.schemas.conversation_gate import DetectionAction
from app.services.document_jobs import DocumentJobs, ExtractedText
from app.storage.paths import upload_file_path
from tests.agent_avatar_support import png_bytes
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_chat import ClaudeChat, open_claude_chat, summarize_at
from tests.claude_requests import Request, misfit_thinking, rewritten, texts
from tests.conftest import TestSession
from tests.test_attachment_inputs import _pdf
from tests.test_chat_steer_routes import steer_envelope
from tests.test_conversations_router import completed_local_run as completed_local_run

SLIDES = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
TOPICS = {
    20: "임차료는 삼백만 원입니다",
    80: "광고비는 이백만 원입니다",
    140: "교육비는 백만 원입니다",
}
LINES = [TOPICS.get(n, f"{n}번째 줄은 월별 기록을 정리한 내용입니다") for n in range(1, 181)]


@pytest.fixture
async def chat(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
    concurrent_sqlite_sessions: None,
) -> AsyncIterator[ClaudeChat]:
    async def read(*_: object) -> ExtractedText:
        return ExtractedText("\n".join(LINES))

    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    monkeypatch.setattr("app.routers.uploads.worker_available", lambda: True)
    monkeypatch.setattr(DocumentJobs, "read", read)
    async with open_claude_chat(client, monkeypatch, tmp_path) as opened:
        yield opened


def _slides() -> bytes:
    out = BytesIO()
    Presentation().save(out)
    return out.getvalue()


async def _upload(chat: ClaudeChat, name: str, data: bytes | str, mime: str = "text/plain") -> str:
    data = data.encode() if isinstance(data, str) else data
    sent = await chat.client.post("/api/uploads", files={"file": (name, data, mime)})
    assert sent.status_code in {200, 201}, sent.text
    return sent.json()["id"]


async def _set_model(**values: Any) -> None:
    async with TestSession() as db:
        await db.execute(update(Model).values(**values))
        await db.commit()


def _unchanged(chat: ClaudeChat, *, besides: tuple[int, ...] = ()) -> None:
    """Only these requests change what the one before them had."""
    assert tuple(changed := rewritten(chat.requests)) == besides, changed
    assert not misfit_thinking(chat.requests)


def _results(request: Request) -> list[str]:
    """What the tools returned, as the model reads it."""
    return [
        str(block["content"])
        for message in request["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
        if block["type"] == "tool_result"
    ]


def _read(first: int, last: int, ident: str, alias: str = "doc1") -> list[dict[str, Any]]:
    args = {"alias": alias, "first": first, "last": last}
    return [THINKING, tool_use("read_document", args, ident)]


def _whole(request: Request) -> str:
    return "\n".join([*texts(request), *_results(request)])


async def test_a_file_that_comes_later_changes_no_number(chat: ClaudeChat) -> None:
    first = await _upload(chat, "sales.txt", "매출은 1,210억 원입니다")
    second = await _upload(chat, "costs.txt", "비용은 940억 원입니다")
    await chat.ask("매출을 알려 줘", attachmentIds=[first])
    await chat.ask("고마워")
    await chat.ask("비용도 알려 줘", attachmentIds=[second])
    await chat.ask("둘을 비교해 줘")

    _unchanged(chat)
    said = _whole(chat.requests[-1])
    assert "[doc1] sales.txt" in said and "[doc2] costs.txt" in said
    assert said.count("1,210억") == said.count("940억") == 1
    assert "instructions" not in said
    system = "".join(block["text"] for block in chat.requests[-1]["system"])
    assert system.count(COMMON) == 1 and "[doc1]" not in system and "sales.txt" not in system


async def test_another_part_of_a_long_document_goes_behind_its_question(chat: ClaudeChat) -> None:
    file = await _upload(chat, "report.pptx", _slides(), SLIDES)
    questions = ["임차료가 얼마야?", "광고비는?", "광고비를 다시 알려 줘", "교육비는?"]
    await chat.ask(questions[0], attachmentIds=[file])
    for question in questions[1:]:
        await chat.ask(question)

    _unchanged(chat)
    said = texts(chat.requests[-1])
    after = {q: "\n".join(said[said.index(q) + 1 :]) for q in questions}
    for question, topic in zip([*questions[:2], questions[3]], TOPICS.values(), strict=True):
        assert topic in after[question]
    for topic in TOPICS.values():
        assert "\n".join(said).count(topic) == 1
    assert TOPICS[80] not in after[questions[2]]


@pytest.mark.parametrize("protection", [None, "redact", "block"])
async def test_what_was_read_is_still_there_in_later_turns(
    chat: ClaudeChat, protection: DetectionAction | None
) -> None:
    if protection:
        await chat.protect(protection)
    file = await _upload(chat, "report.pptx", _slides(), SLIDES)
    chat.wire.script = [_read(100, 150, "toolu_read"), [THINKING, text("읽었습니다")]]
    await chat.ask("임차료가 얼마야?", attachmentIds=[file])
    await chat.ask("고마워")
    await chat.ask("이어서 정리해 줘")

    _unchanged(chat)
    for request in chat.requests[1:]:
        assert TOPICS[140] in _results(request)[0] and "[doc1:L100–L150]" in _results(request)[0]
    assert TOPICS[140] not in str(await chat.stored())


async def test_a_page_that_a_question_names(chat: ClaudeChat) -> None:
    pages = [f"page {number} holds BODY{number}" for number in range(1, 5)]
    file = await _upload(chat, "plan.pdf", _pdf(*pages), "application/pdf")
    await chat.ask("2쪽을 요약해 줘", attachmentIds=[file])
    assert "BODY2" in _whole(chat.requests[0]) and "BODY1" not in _whole(chat.requests[0])
    await chat.ask("3쪽은?")
    assert "BODY3" in _whole(chat.requests[-1]) and "BODY1" not in _whole(chat.requests[-1])
    await chat.ask("전체를 요약해 줘")
    assert "BODY1" in _whole(chat.requests[-1])
    before = _whole(chat.requests[-1]).count("BODY4")
    await chat.ask("4쪽은?")

    _unchanged(chat)
    assert _whole(chat.requests[-1]).count("BODY4") == before


async def test_files_that_do_not_fit_together(chat: ClaudeChat) -> None:
    """The oldest leaves whole, once, however often the model calls a tool after that."""
    await _set_model(context_window=130_000)
    files = [
        await _upload(
            chat, f"{name}.txt", f"{name} 시작\n" + "가나다라마바사\n" * 4_000 + f"{name} 끝"
        )
        for name in ("하나", "둘", "셋")
    ]
    await chat.ask("하나를 읽어 줘", attachmentIds=files[:1])
    await chat.ask("둘을 읽어 줘", attachmentIds=files[1:2])
    looks = [[THINKING, tool_use("current_datetime", {}, f"toolu_look_{n}")] for n in range(6)]
    chat.wire.script = [*looks, [THINKING, text("읽었습니다")]]
    third = len(chat.requests)
    await chat.ask("셋을 읽어 줘", attachmentIds=files[2:])
    chat.wire.script = [_read(1, 3, "toolu_again"), [THINKING, text("다시 읽었습니다")]]
    await chat.ask("하나의 앞부분을 다시 알려 줘")
    await chat.ask("고마워")

    _unchanged(chat, besides=(third,))
    for request in chat.requests[third:]:
        said = "\n".join(texts(request))
        assert "하나 시작" not in said and "[doc1: left out to make room" in said
        assert "[doc1] 하나.txt" in said
        assert all(f"{name} {end}" in said for name in ("둘", "셋") for end in ("시작", "끝"))
        assert "(partial)" not in said
    assert "하나 시작" in _results(chat.requests[-1])[-2]


async def test_a_picture_in_every_question(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(document_tools, "MAX_IMAGES_PER_CALL", 4)
    await _set_model(supports_vision=True)
    for number in range(6):
        picture = png_bytes(color=(number, 0, 0))
        file = await _upload(chat, f"{number}.png", picture, "image/png")
        await chat.ask(f"{number}번째 그림이야", attachmentIds=[file])

    _unchanged(chat, besides=(8,))
    shown = [str(request["messages"]).count("'type': 'image'") for request in chat.requests[::2]]
    assert shown == [1, 2, 3, 4, 1, 2]
    said = _whole(chat.requests[-1])
    assert "[doc1] 0.png" in said and "[doc1: left out to make room for newer images]" in said


async def test_the_same_content_twice(chat: ClaudeChat) -> None:
    first = await _upload(chat, "a.txt", "같은 내용 ONLY-ONCE")
    copy = await _upload(chat, "b.txt", "같은 내용 ONLY-ONCE")
    await chat.ask("읽어 줘", attachmentIds=[first])
    await chat.ask("이것도 읽어 줘", attachmentIds=[copy])
    await chat.ask("고마워")

    _unchanged(chat)
    said = _whole(chat.requests[-1])
    assert said.count("ONLY-ONCE") == 1 and "[doc2: same input as doc1]" in said


async def test_a_file_that_was_removed(chat: ClaudeChat) -> None:
    removed = await _upload(chat, "removed.pptx", _slides(), SLIDES)
    kept = await _upload(chat, "kept.txt", "남은 파일 KEPT")
    chat.wire.script = [_read(100, 150, "toolu_read"), [THINKING, text("읽었습니다")]]
    await chat.ask("임차료가 얼마야?", attachmentIds=[removed])
    await chat.ask("이것도 읽어 줘", attachmentIds=[kept])
    async with TestSession() as db:
        await db.execute(
            delete(MessageAttachment).where(MessageAttachment.id == uuid.UUID(removed))
        )
        await db.commit()
    before = len(chat.requests)
    await chat.ask("고마워")

    _unchanged(chat, besides=(before,))
    said = _whole(chat.requests[-1])
    assert not any(topic in said for topic in TOPICS.values())
    assert "[document result unavailable]" in said
    assert "[doc2] kept.txt" in said and "KEPT" in said and "[doc1" not in said


async def test_a_question_with_a_file_that_was_edited_or_answered_again(chat: ClaudeChat) -> None:
    names = ("first", "second", "third")
    files = [await _upload(chat, f"{name}.txt", f"{name} BODY") for name in names]
    await chat.ask("하나", attachmentIds=files[:1])
    await chat.ask("둘", attachmentIds=files[1:2])
    await chat.regenerate("둘")
    assert "[doc2] second.txt" in _whole(chat.requests[-1])
    head, _, before = await chat._around("둘")
    await chat.ask(
        "셋", operation="edit", checkpointId=before, expectedHead=head, attachmentIds=files[2:]
    )

    said = _whole(chat.requests[-1])
    assert "[doc1] first.txt" in said and "[doc2] third.txt" in said and "second" not in said
    assert not misfit_thinking(chat.requests)


async def test_an_instruction_added_to_a_working_run_stays_as_it_was_written(
    chat: ClaudeChat,
) -> None:
    pages = [f"BODY{number}" for number in range(1, 4)]
    file = await _upload(chat, "plan.pdf", _pdf(*pages), "application/pdf")

    async def add() -> None:
        body = steer_envelope(chat.id, (await chat.runs())[-1].id, text="3쪽도 봐 줘")
        sent = await chat.client.post(f"/api/conversations/{chat.id}/ag-ui/runs", json=body)
        assert sent.status_code == 200, sent.text

    chat.wire.meanwhile[0] = add
    await chat.ask("2쪽을 요약해 줘", attachmentIds=[file])
    await chat.ask("고마워")

    _unchanged(chat)
    said = texts(chat.requests[1])
    assert said[-1] == "3쪽도 봐 줘" and "BODY3" not in _whole(chat.requests[1])
    async with TestSession() as db:
        assert [row.status for row in await db.scalars(select(ConversationRunSteer))] == ["applied"]


async def test_a_file_from_a_turn_that_was_summarized(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    summarize_at(monkeypatch, 8, keep=3)
    old = await _upload(chat, "old.pptx", _slides(), SLIDES)
    new = await _upload(chat, "new.txt", "새 파일 NEW")
    await chat.ask("임차료가 얼마야?", attachmentIds=[old])
    chat.wire.script = [_read(100, 150, "toolu_read"), [THINKING, text("읽었습니다")]]
    await chat.ask("뒷부분도 읽어 줘")
    await chat.ask("이것도 읽어 줘", attachmentIds=[new])

    asked = [one for one in chat.requests if one.get("tools")]
    said = _whole(asked[-1])
    assert "Here is a summary" in said and "[doc1] old.pptx" not in said
    assert "[doc2] new.txt" in said and TOPICS[140] in said


async def test_an_office_file_of_a_summarized_turn_is_read_again(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    summarize_at(monkeypatch, 8, keep=1)
    file = await _upload(chat, "report.pptx", _slides(), SLIDES)
    await chat.ask("임차료가 얼마야?", attachmentIds=[file])
    await chat.ask("고마워")
    chat.wire.script = [
        [text("요약")],
        _read(130, 150, "toolu_read"),
        [THINKING, text("읽었습니다")],
    ]
    await chat.ask("뒷부분을 다시 읽어 줘")
    said = _whole(chat.requests[-1])
    assert "Here is a summary" in said and "[doc1] report.pptx" not in said
    assert TOPICS[140] in _results(chat.requests[-1])[-1]


@pytest.mark.parametrize("name", ["note.txt", "plan.pdf", "report.pptx"])
async def test_a_file_that_is_no_longer_on_the_disk(chat: ClaudeChat, name: str) -> None:
    data, mime = {
        "note.txt": ("BODY1\nBODY2", "text/plain"),
        "plan.pdf": (_pdf("BODY1", "BODY2"), "application/pdf"),
        "report.pptx": (_slides(), SLIDES),
    }[name]
    file = await _upload(chat, name, data, mime)
    chat.wire.script = [_read(2, 2, "toolu_read"), [THINKING, text("읽었습니다")]]
    await chat.ask("읽어 줘", attachmentIds=[file])
    async with TestSession() as db:
        stored = await db.get_one(MessageAttachment, uuid.UUID(file))
        path = upload_file_path(stored.storage_path, stored.tenant_id)
    await asyncio.to_thread(path.unlink)
    before = len(chat.requests)
    chat.wire.script = [_read(1, 1, "toolu_again"), [THINKING, text("읽지 못했습니다")]]
    await chat.ask("다시 읽어 줘")
    await chat.ask("고마워")

    _unchanged(chat, besides=(before,))
    earlier, again = _results(chat.requests[-1])[:2]
    assert "[document result unavailable]" in earlier and "Document unavailable" in again


async def test_a_file_that_is_read_once_another_tool_was_approved(chat: ClaudeChat) -> None:
    """The run that goes on did not call the model before it reads."""
    files = [
        await _upload(chat, "note.txt", "첫 파일"),
        await _upload(chat, "report.pptx", _slides(), SLIDES),
    ]
    await chat.ask("읽어 줘", attachmentIds=files[:1])
    await chat.ask_before("current_datetime")
    call = tool_use("current_datetime", {}, "toolu_time")
    chat.wire.script = [
        [*_read(130, 150, "toolu_read", alias="doc2"), call],
        [THINKING, text("읽었습니다")],
    ]
    assert (await chat.ask("이것도 읽어 줘", attachmentIds=files[1:])).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"
    await chat.ask_before()
    await chat.ask("고마워")

    _unchanged(chat)
    assert any(TOPICS[140] in result for result in _results(chat.requests[-1]))


async def test_a_file_that_left_comes_back_for_a_model_that_takes_more(chat: ClaudeChat) -> None:
    await _set_model(context_window=130_000)
    files = [
        await _upload(chat, f"{name}.txt", f"{name} 시작\n" + "가나다라마바사\n" * 4_000)
        for name in ("하나", "둘", "셋")
    ]
    for number, name in enumerate(("하나", "둘", "셋")):
        await chat.ask(f"{name} 파일이야", attachmentIds=files[number : number + 1])
    await chat.regenerate("셋 파일이야")
    assert "하나 시작" not in _whole(chat.requests[-1])
    larger = len(chat.requests)
    await _set_model(context_window=1_000_000)
    await chat.ask("고마워")
    await chat.ask("이어서 해 줘")
    assert "하나 시작" in _whole(chat.requests[larger])
    assert not rewritten(chat.requests[larger:])
    smaller = len(chat.requests)
    await _set_model(context_window=130_000)
    await chat.ask("다시 작은 모델이야")
    await chat.ask("고마워")

    assert "하나 시작" not in _whole(chat.requests[smaller])
    assert not rewritten(chat.requests[smaller:]) and not misfit_thinking(chat.requests)
    await chat.edit("셋 파일이야", "셋은 됐어")
    assert "하나 시작" in _whole(chat.requests[-1])
