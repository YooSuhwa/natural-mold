"""The main chat tells a recall where it stood, also once it leaves earlier turns out."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient, Response
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import moldy_budget
from app.agent_runtime.runtime.memory_recall_middleware import MemoryRecallMiddleware
from app.agent_runtime.runtime.placed_context import PlacedRecall
from app.config import settings
from app.conversation_runs.sources import SUBAGENT_RESULT
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.model import Model
from tests.anthropic_wire import THINKING, direct_claude, text
from tests.claude_chat import ChatWire, ClaudeChat, keep_chats_here
from tests.claude_requests import misfit_thinking, spoken
from tests.conftest import TEST_USER_ID
from tests.login_fixture import fixture_access
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_memory_recall import _save
from tests.test_moldy_sessions import HOME, SESSIONS, request
from tests.test_moldy_sessions import configured as configured


class MainChat(ClaudeChat):
    async def post(self, **body: Any) -> Response:
        home = (await self.client.get(HOME)).json()
        names = ("main_conversation_id", "main_generation", "context_revision", "checkpoint_id")
        moldy = {"main": {name: home[name] for name in names}}
        return await super().post(**body, forwardedProps={"moldy": moldy})


@pytest.fixture
async def main_chat(
    detached_reader: Any,
    client: AsyncClient,
    db: AsyncSession,
    configured: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
    concurrent_sqlite_sessions: None,
) -> AsyncIterator[MainChat]:
    saver = keep_chats_here(monkeypatch, tmp_path)
    model = await db.get_one(Model, configured)
    model.provider, model.model_name = "anthropic", "claude-opus-5-6"
    model.context_window = 1_000_000
    await db.commit()
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    opened = (await client.post(SESSIONS, json=request())).json()
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", False)
    wire = ChatWire()
    with direct_claude(monkeypatch, wire):
        chat, agent = (uuid.UUID(opened[name]) for name in ("conversation_id", "agent_id"))
        yield MainChat(client, chat, agent, saver, wire)


TOPICS = ("매출", "비용", "환율", "재고", "급여", "세금", "배당")


def _recalled(topic: str) -> PlacedRecall:
    return PlacedRecall(topic, "2026-12-30", ((uuid.uuid4(), f"- {topic} 기준"),))


async def test_the_recall_of_a_question_that_two_summaries_replaced(
    main_chat: MainChat, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(moldy_budget, "cap", lambda _: 60_000)
    for topic in TOPICS:
        await _save(db, f"{topic} 기준: {topic} 문서를 따른다")
    await db.commit()
    for topic in TOPICS:
        main_chat.wire.script = [[THINKING, text("답변 " * 6000)]]
        await main_chat.ask(topic)

    summaries = set()
    for asked, sent in enumerate(main_chat.requests):
        said = [text for _, text in spoken(sent) if not text.startswith("답변")]
        first = next(at for at, text in enumerate(said) if text in TOPICS)
        left = TOPICS.index(said[first])
        assert said[first::2] == list(TOPICS[left : asked + 1])
        for recall, topic in zip(said[first - 1 :: 2], TOPICS[left:], strict=False):
            assert recall.startswith("<recalled_memories") and f"{topic} 기준" in recall
        if left:
            summaries.add(left)
            assert sent["messages"][0]["role"] == "assistant" and first == 3
            assert said[1].startswith("<recalled_memories")
            assert f"{TOPICS[left - 1]} 기준" in said[1]
    assert len(summaries) >= 2
    assert not misfit_thinking(main_chat.requests)


async def _withdraw(db: AsyncSession, run: ConversationRun) -> None:
    """The turn stands on the result of a task that nobody may read any more."""
    await db.execute(
        update(ConversationRunInput)
        .where(ConversationRunInput.run_id == run.id)
        .values(source=SUBAGENT_RESULT)
    )
    await db.commit()


async def test_the_recall_of_a_withdrawn_question_does_not_come_back_after_a_summary(
    main_chat: MainChat, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last question before the summary recalled nothing, the one before it is withdrawn."""
    monkeypatch.setattr(moldy_budget, "cap", lambda _: 60_000)
    kept, withdrawn, silent = TOPICS[:3]
    for topic in TOPICS:
        if topic != silent:
            await _save(db, f"{topic} 기준: {topic} 문서를 따른다")
    await db.commit()
    for topic in TOPICS:
        main_chat.wire.script = [[THINKING, text("답변 " * 6000)]]
        run = await main_chat.ask(topic)
        if topic == withdrawn:
            assert f"{withdrawn} 기준" in str(main_chat.requests[-1])
            await _withdraw(db, run)

    after = main_chat.requests[TOPICS.index(silent) :]
    assert not any(f"{withdrawn} 기준" in str(request) for request in after)
    assert any(
        said[0].startswith("앞선") and f"{kept} 기준" in said[1] and said[3] == TOPICS[3]
        for said in ([text for _, text in spoken(request)] for request in after)
    )


def test_a_withdrawn_question_takes_its_recall_along() -> None:
    chat: list[AnyMessage] = [
        message
        for topic in TOPICS[:4]
        for message in (HumanMessage(topic, id=topic), AIMessage("답변", id=f"{topic} 답변"))
    ]
    step = MemoryRecallMiddleware([_recalled(topic) for topic in TOPICS[:4]])

    def sent(messages: list[AnyMessage]) -> list[str]:
        request = ModelRequest(
            model=FakeListChatModel(responses=[]),
            messages=messages,
            state={"messages": chat},
        )
        return [
            message.text.splitlines()[1] if message.name else message.text
            for message in step.wrap_model_call(request, lambda final: final.messages)
            if message.type == "human"
        ]

    assert sent(chat[2:]) == [t for topic in TOPICS[1:4] for t in (f"- {topic} 기준", topic)]
    summary = AIMessage("앞선 2개 메시지의 주제 발췌입니다.")
    assert sent([summary, *chat[2:4], *chat[6:]]) == [
        "- 매출 기준",
        *(t for topic in ("비용", "재고") for t in (f"- {topic} 기준", topic)),
    ]
