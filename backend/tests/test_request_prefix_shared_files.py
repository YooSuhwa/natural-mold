"""Files of another chat and of the main chat on the real run path: every request starts with the
one before it, and a file that the person may no longer read is not sent again."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.message_attachment import MessageAttachment
from app.models.user import User
from app.services.document_jobs import DocumentJobs, ExtractedText
from tests.anthropic_wire import THINKING, text
from tests.claude_chat import ClaudeChat, open_claude_chat
from tests.conftest import TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_attachment_inputs import _pdf
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_main_chat_placement import main_chat as main_chat
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_files import (
    LINES,
    SLIDES,
    TOPICS,
    _read,
    _results,
    _slides,
    _unchanged,
    _upload,
    _whole,
)

type Take = Callable[[str], Awaitable[None]]


@pytest.fixture(autouse=True)
def office_files(monkeypatch: pytest.MonkeyPatch) -> None:
    async def read(*_: object) -> ExtractedText:
        return ExtractedText("\n".join(LINES))

    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    monkeypatch.setattr("app.routers.uploads.worker_available", lambda: True)
    monkeypatch.setattr(DocumentJobs, "read", read)


@pytest.fixture
async def chat(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
    concurrent_sqlite_sessions: None,
) -> AsyncIterator[ClaudeChat]:
    async with open_claude_chat(client, monkeypatch, tmp_path) as opened:
        yield opened


async def _next_chat(chat: ClaudeChat) -> ClaudeChat:
    """Another chat with the same agent."""
    async with TestSession() as db:
        old = await db.get_one(Conversation, chat.id)
        agent = await db.get_one(Agent, chat.agent_id)
        new = Conversation(
            agent_id=agent.id,
            title="다음 대화",
            user_id=old.user_id,
            org_id=old.org_id,
            tenant_id=old.tenant_id,
            agent_name_snapshot=agent.name,
            last_activity_at=old.last_activity_at,
        )
        db.add(new)
        await db.commit()
        return replace(chat, id=new.id, questions={})


def _from_other_chats(*files: str) -> dict[str, Any]:
    return {
        "resourceContext": {
            "resources": [{"kind": "file", "id": file, "label": "자료"} for file in files]
        }
    }


async def _someone_else() -> uuid.UUID:
    other = User(id=uuid.uuid4(), email="other@test.com", name="다른 사람")
    async with TestSession() as db:
        db.add(other)
        await db.commit()
    return other.id


async def _give_chat_away(file: str) -> None:
    other = await _someone_else()
    async with TestSession() as db:
        chat_id = (await db.get_one(MessageAttachment, uuid.UUID(file))).conversation_id
        await db.execute(
            update(Conversation).where(Conversation.id == chat_id).values(user_id=other)
        )
        await db.commit()


async def _give_file_away(file: str) -> None:
    other = await _someone_else()
    async with TestSession() as db:
        await db.execute(
            update(MessageAttachment)
            .where(MessageAttachment.id == uuid.UUID(file))
            .values(user_id=other)
        )
        await db.commit()


async def _remove(file: str) -> None:
    async with TestSession() as db:
        await db.delete(await db.get_one(MessageAttachment, uuid.UUID(file)))
        await db.commit()


async def _talk_about(chat: ClaudeChat, slides: dict[str, Any], plan: dict[str, Any]) -> None:
    """The slides, a part of them that a later question is about, what the model read of them,
    and a page of the plan."""
    await chat.ask("임차료가 얼마야?", **slides)
    await chat.ask("광고비는?")
    chat.wire.script = [_read(100, 150, "toolu_read"), [THINKING, text("읽었습니다")]]
    await chat.ask("뒷부분도 읽어 줘")
    await chat.ask("2쪽을 요약해 줘", **plan)
    await chat.ask("고마워")


def _all_there(chat: ClaudeChat, *others: int) -> None:
    """The requests that began ``others`` belong to chats of their own."""
    _unchanged(chat, besides=others)
    said = _whole(chat.requests[-1])
    assert "[doc1] sales.pptx" in said and "[doc2] plan.pdf" in said
    assert TOPICS[20] in said and TOPICS[80] in said and "BODY2" in said
    assert any(TOPICS[140] in result for result in _results(chat.requests[-1]))


def _slides_are_gone(chat: ClaudeChat, *others: int, before: int) -> None:
    _unchanged(chat, besides=(*others, before))
    for request in chat.requests[before:]:
        said = _whole(request)
        assert not any(topic in said for topic in TOPICS.values())
        assert "[document result unavailable]" in said
        assert "[doc2] plan.pdf" in said and "BODY2" in said


async def _two_files(chat: ClaudeChat) -> tuple[str, str]:
    plan = _pdf(*(f"page {number} holds BODY{number}" for number in range(1, 4)))
    return (
        await _upload(chat, "sales.pptx", _slides(), SLIDES),
        await _upload(chat, "plan.pdf", plan, "application/pdf"),
    )


@pytest.mark.parametrize("take", [_give_chat_away, _give_file_away, _remove])
async def test_files_of_another_chat(chat: ClaudeChat, take: Take) -> None:
    slides, plan = await _two_files(chat)
    await chat.ask("발표 자료야", attachmentIds=[slides])
    plans = await _next_chat(chat)
    await plans.ask("계획서야", attachmentIds=[plan])
    here = await _next_chat(chat)
    await _talk_about(here, _from_other_chats(slides), _from_other_chats(plan))
    _all_there(here, 2, 4)

    await take(slides)
    before = len(here.requests)
    here.wire.script = [_read(1, 30, "toolu_again"), [THINKING, text("읽지 못했습니다")]]
    await here.ask("앞부분을 다시 읽어 줘")
    assert "Document unavailable" in _results(here.requests[-1])[-1]
    await here.ask("고마워")
    _slides_are_gone(here, 2, 4, before=before)


@pytest.mark.parametrize("shared", [False, True])
async def test_files_of_the_main_chat(main_chat: ClaudeChat, shared: bool) -> None:
    slides, plan = await _two_files(main_chat)
    if shared:
        other = await seed_conversation_with_agent()
        async with TestSession() as db:
            await db.execute(update(MessageAttachment).values(conversation_id=other))
            await db.commit()
        await _talk_about(main_chat, _from_other_chats(slides), _from_other_chats(plan))
    else:
        await _talk_about(main_chat, {"attachmentIds": [slides]}, {"attachmentIds": [plan]})
    _all_there(main_chat)

    await _remove(slides)
    before = len(main_chat.requests)
    await main_chat.ask("이어서 해 줘")
    _slides_are_gone(main_chat, before=before)
