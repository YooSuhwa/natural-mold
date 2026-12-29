"""Each question keeps the recall it was first sent with, made again from its record."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.memory_context import load_memory_context_in
from app.agent_runtime.runtime.placed_context import PlacedRecall
from app.models.conversation_run import ConversationRun
from app.models.memory import (
    MemoryRecall,
    MemoryRecallRun,
    MemoryRecord,
    UserMemorySettings,
)
from app.services import memory_lifecycle, memory_recall
from app.services.memory_recall import RunRecall
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.sqlite_test_engine import TestSession
from tests.test_memory_recall import USER, _run, _save
from tests.test_memory_run_paths import _cfg
from tests.test_memory_service import _seed_agent

CONTEXT = unit_context(TEST_USER_ID)
DAWN = datetime(2026, 12, 27, 16, 30)
"""Already the 28th in Seoul."""


@pytest.fixture
async def chat(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> tuple[uuid.UUID, uuid.UUID, MemoryRecord]:
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(memory_recall, "_now", lambda: DAWN)
    agent_id, conversation_id = await _seed_agent(db)
    record = await _save(db, "세션 만료 시간은 30분이다")
    await db.execute(update(MemoryRecord).values(updated_at=DAWN))
    await db.commit()
    return agent_id, conversation_id, record


async def _recall(run: ConversationRun, *, again: str | None = None) -> RunRecall:
    return await memory_recall.timed_recall_for_run(
        TestSession, CONTEXT, run_id=str(run.id), filters=USER, question_id=again
    )


async def _asked(
    db: AsyncSession, chat: tuple[uuid.UUID, uuid.UUID, MemoryRecord], question: str, at: int = 0
) -> tuple[PlacedRecall, ...]:
    """A turn whose recall was sent with ``question``, the message id being its first word."""
    agent_id, conversation_id, _ = chat
    run = await _run(db, conversation_id, agent_id, question, at=DAWN + timedelta(minutes=at))
    placed = (await _recall(run)).placed
    await db.execute(
        update(MemoryRecallRun)
        .where(MemoryRecallRun.run_id == str(run.id))
        .values(created_at=run.created_at)
    )
    await db.commit()
    for item in placed:
        if item.keep_question:
            await item.keep_question(question.split()[0])
    return placed


def _lines(placed: tuple[PlacedRecall, ...]) -> list[str]:
    return [line for item in placed for _, line in item.lines]


async def test_dates_are_the_persons_and_stay_the_same_later(
    db: AsyncSession, chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = "- (사실 · 개인 · 사람이 확인함 · 2026-12-28 저장) 세션 만료 시간은 30분이다"
    (first,) = await _asked(db, chat, "세션 만료 시간은?")
    assert first.question_id is None and _lines((first,)) == [line]

    monkeypatch.setattr(memory_recall, "_now", lambda: DAWN + timedelta(days=5))
    later = await _asked(db, chat, "안녕하세요", at=5 * 24 * 60)

    assert [(item.question_id, item.day) for item in later] == [("세션", "2026-12-28")]
    assert _lines(later) == [line]


async def test_a_recall_keeps_the_time_zone_of_its_run(db: AsyncSession, chat) -> None:
    await _asked(db, chat, "세션 만료 시간은?")
    clock = ["2026-12-27T08:30:00-08:00", "", "America/Los_Angeles"]
    await db.execute(update(ConversationRun).values(metadata_json={"basic_tools_v2": clock}))
    await db.commit()

    (item,) = await _asked(db, chat, "안녕하세요", at=1)

    assert item.day == "2026-12-27" and "2026-12-27 저장" in _lines((item,))[0]


async def test_a_recall_from_before_questions_were_recorded_stays_out(
    db: AsyncSession, chat
) -> None:
    await _asked(db, chat, "세션 만료 시간은?")
    await db.execute(update(MemoryRecallRun).values(question_message_id=None))
    await db.commit()

    assert await _asked(db, chat, "안녕하세요", at=1) == ()


async def test_a_recall_of_another_person_stays_out(db: AsyncSession, chat) -> None:
    await _asked(db, chat, "세션 만료 시간은?")
    for model in (MemoryRecallRun, MemoryRecall):
        await db.execute(update(model).values(user_id=uuid.uuid4()))
    await db.commit()

    assert await _asked(db, chat, "안녕하세요", at=1) == ()


async def test_a_memory_that_is_no_longer_readable_leaves_every_question(
    db: AsyncSession, chat
) -> None:
    record = chat[2]
    await _asked(db, chat, "세션 만료 시간은?")
    await memory_lifecycle.revoke(db, context=CONTEXT, memory_id=record.id, reason=None)
    await db.commit()
    assert await _asked(db, chat, "안녕하세요", at=1) == ()

    await memory_lifecycle.restore(db, context=CONTEXT, memory_id=record.id)
    await db.commit()
    assert len(_lines(await _asked(db, chat, "고마워", at=2))) == 1

    await memory_lifecycle.delete_one(db, context=CONTEXT, memory_id=record.id)
    await db.commit()
    assert await _asked(db, chat, "안녕", at=3) == ()


async def test_an_answer_written_again_reuses_the_recall_of_its_question(
    db: AsyncSession, chat
) -> None:
    agent_id, conversation_id, _ = chat
    first = await _asked(db, chat, "세션 만료 시간은?")
    await _save(db, "세션 만료 알림은 5분 전에 보낸다")
    await db.commit()

    run = await _run(db, conversation_id, agent_id, "세션 만료 시간은?")
    again = await _recall(run, again="세션")

    assert again.mode == "reused"
    assert _lines(again.placed) == _lines(first)
    assert [item.question_id for item in again.placed] == ["세션"]
    receipts = list(await db.scalars(select(MemoryRecallRun.question_message_id)))
    assert receipts == ["세션", "세션"]


@pytest.mark.real_deadlines
async def test_earlier_recalls_do_not_wait_for_this_turns_search(
    db: AsyncSession, chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_id, conversation_id, _ = chat
    first = await _asked(db, chat, "세션 만료 시간은?")

    async def stuck(*args: object, **kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(memory_recall, "recall_for_run", stuck)
    timed_out = await _recall(await _run(db, conversation_id, agent_id, "세션 규칙은?"))

    assert timed_out.mode == "fallback" and timed_out.records == ()
    assert [item.question_id for item in timed_out.placed] == ["세션"]
    assert _lines(timed_out.placed) == _lines(first)


@pytest.mark.parametrize("path", ["chat", "off", "api", "trigger", "subagent"])
async def test_only_a_run_that_may_read_personal_memory_gets_earlier_recalls(
    db: AsyncSession, chat, path: str
) -> None:
    agent_id, conversation_id, _ = chat
    await _asked(db, chat, "세션 만료 시간은?")
    run = await _run(db, conversation_id, agent_id, "안녕하세요")
    if path == "off":
        await db.merge(UserMemorySettings(user_id=TEST_USER_ID, memory_enabled=False))
    elif path != "chat":
        run.run_source = path.upper()
    await db.commit()
    cfg = _cfg(agent_id, "chat" if path == "off" else path)
    cfg.memory_run_id = str(run.id)

    await load_memory_context_in(cfg, db)

    assert bool(cfg.memory_recalls_placed) is (path == "chat")


async def test_a_search_result_gives_the_same_date_and_no_id(db: AsyncSession, chat) -> None:
    hits = await memory_recall.search(db, CONTEXT, queries=["세션 만료"], filters=USER)

    (hit,) = hits
    assert "2026-12-28 저장" in hit.line and str(hit.record.id) not in hit.line
