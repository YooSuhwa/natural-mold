"""A Room agent, which mostly has no date tool, is told when each question came in."""

import asyncio
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import available_timezones

import pytest
from ko_pii.patterns import birth
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer
from app.agent_runtime.temporal import asked_at
from app.authz.room_execution_context import RoomExecutionContext
from app.config import settings
from app.conversation_gate.room_instructions import question_dates
from app.database import Base
from app.guardrails.detectors import PACKS, detect
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.model import Model
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.user import User
from app.schemas.conversation_gate import ConversationGateConfig, DetectionAction
from app.schemas.room_automation import RoomAutomationCreate
from app.services import conversation_agent_context, conversation_run_worker, room_automations
from app.services.conversation_run_recovery import recover_stale_chat_runs
from app.services.conversation_run_task_registry import RunTaskRegistry
from app.services.room_peer_child import start_parked_peer_child
from app.services.room_work_commands import advance_room_work_command
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_requests import Request, misfit_thinking, rewritten, texts
from tests.conftest import TestSession
from tests.rooms.test_room_instruction_placement import (
    CITE,
    RoomWork,
    completed_local_run,
    scene,
    work,
)
from tests.rooms.test_room_request_prefix import _answer
from tests.test_conversation_gate_web_input_shapes import _publish_policy

__all__ = ["completed_local_run", "scene", "work"]

SEOUL, NEW_YORK = "Asia/Seoul", "America/New_York"
LAST_DAY = datetime(2026, 12, 31, 14, 50, tzinfo=UTC)
NEW_YEAR = datetime(2026, 12, 31, 15, 10, tzinfo=UTC)
TITLE = "오늘 날짜를 적어 회의록 제목을 써 줘"
DAY = re.compile(r"20\d\d-\d\d-\d\d")


@dataclass
class Clock:
    now: datetime = LAST_DAY


@pytest.fixture
def clock() -> Iterator[Clock]:
    """When the work that is added next is asked for."""
    clock = Clock()

    def ask(_mapper: object, _connection: object, attempt: RoomAssignment) -> None:
        attempt.created_at = clock.now

    event.listen(RoomAssignment, "before_insert", ask)
    try:
        yield clock
    finally:
        event.remove(RoomAssignment, "before_insert", ask)


async def _live_in(work: RoomWork, zone: str) -> None:
    async with TestSession() as db:
        user = await db.get_one(User, work.scene.actor.user_id)
        user.preferences = {"execution_timezone": zone}
        await db.commit()


def _dates(request: Request) -> list[str]:
    """The dates in front of the questions of a request; nothing else in it names one."""
    said = texts(request)
    assert not DAY.search(str(request["system"])) and not DAY.search(str(request.get("tools")))
    found = [at for at, words in enumerate(said) if DAY.search(words)]
    assert not any(at + 1 in found for at in found)
    return [said[at] for at in found]


async def _is_away_from(work: RoomWork, day: str) -> None:
    """Neither the chat nor anything that is read from it or shown of it says ``day``."""
    saver = checkpointer._checkpointer
    assert isinstance(saver, InMemorySaver)
    assert day not in str([row async for row in saver.alist(None)])
    async with TestSession() as db:
        kept = {
            table.name: str((await db.execute(select(table))).all())
            for table in Base.metadata.sorted_tables
        }
    assert any(TITLE in rows for rows in kept.values())
    assert not [name for name, rows in kept.items() if day in rows]


@pytest.mark.parametrize("protection", [None, "redact", "block"])
@pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])
async def test_each_question_keeps_the_day_it_was_asked_on(
    work: RoomWork,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    prepared: bool,
    protection: DetectionAction | None,
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared)
    if protection:
        async with TestSession() as db:
            policy = ConversationGateConfig(web_mode="enforce", on_detection=protection)
            await _publish_policy(db, policy)
    await work.instruct(CITE)
    attempt = await work.ask(TITLE)
    clock.now = NEW_YEAR
    attempt = await work.go_on(attempt, "하나 더 써 줘")
    await work.go_on(attempt, "짧게 줄여 줘")

    first, second, third = work.wire.requests
    old, new = asked_at(LAST_DAY, SEOUL), asked_at(NEW_YEAR, SEOUL)
    assert "2026-12-31 목요일 23:50 (Asia/Seoul)" in old and "2027-01-01 금요일" in new
    assert texts(first) == [CITE, old, TITLE]
    assert (_dates(second), _dates(third)) == ([old, new], [old, new, new])
    assert texts(second)[-2] == texts(third)[-2] == new
    assert not rewritten(work.wire.requests) and not misfit_thinking(work.wire.requests)
    async with TestSession() as db:
        paths = set(await db.scalars(select(ConversationRun.llm_path)))
    assert paths == {"lease" if prepared else "ordinary"}
    await _is_away_from(work, "2026-12-31 목요일")


async def test_the_zone_is_the_one_the_work_began_in(work: RoomWork, clock: Clock) -> None:
    await _live_in(work, NEW_YORK)
    attempt = await work.ask(TITLE)
    await _live_in(work, SEOUL)
    clock.now = NEW_YEAR
    await work.go_on(attempt, "하나 더 써 줘")

    first, second = work.wire.requests
    assert "2026-12-31 목요일 09:50 (America/New_York)" in _dates(first)[0]
    assert _dates(second) == [asked_at(LAST_DAY, NEW_YORK), asked_at(NEW_YEAR, NEW_YORK)]
    assert f"- 시간대: {NEW_YORK}" in str(first["system"])
    assert not rewritten(work.wire.requests)


async def test_the_day_stays_when_the_work_goes_on_after_an_answer(
    work: RoomWork, clock: Clock
) -> None:
    await _live_in(work, NEW_YORK)
    work.wire.script = [
        [THINKING, tool_use("ask_user", {"question": "Which day works?"})],
        [THINKING, text("제목")],
    ]
    attempt = await work.ask(TITLE, ends="interrupted")
    clock.now = NEW_YEAR
    await _answer(work, attempt, "주간 회의")

    assert [_dates(request) for request in work.wire.requests] == [
        [asked_at(LAST_DAY, NEW_YORK)]
    ] * 2
    assert not rewritten(work.wire.requests) and not misfit_thinking(work.wire.requests)


async def test_another_server_that_takes_over_is_given_the_same_day(
    work: RoomWork, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    monkeypatch.setattr(settings, "chat_stream_retry_providers", ["anthropic"])
    await _live_in(work, NEW_YORK)
    asked, never = asyncio.Event(), asyncio.Event()
    given = []

    async def read(db: AsyncSession, room: RoomExecutionContext) -> tuple[tuple[str, str], ...]:
        given.append(await question_dates(db, room))
        return given[-1]

    monkeypatch.setattr(conversation_agent_context, "question_dates", read)

    async def silence() -> None:
        asked.set()
        await never.wait()

    work.wire.meanwhile[0] = silence
    lost = asyncio.create_task(work.ask(TITLE))
    async with asyncio.timeout(30):
        await asked.wait()
    await _live_in(work, SEOUL)
    before = len(given)
    other = RunTaskRegistry(worker_instance_id="another-server")
    with monkeypatch.context() as restarted:
        restarted.setattr(conversation_run_worker, "get_run_task_registry", lambda: other)
        await recover_stale_chat_runs(
            session_factory=TestSession,
            stale_before=utc_now_naive() + timedelta(hours=1),
            registry=other,
            company_session=lambda _: TestSession(),
        )
    await asyncio.gather(*(run for ident in other.active_run_ids() if (run := other.get(ident))))
    never.set()
    await asyncio.gather(lost, return_exceptions=True)

    async with TestSession() as db:
        assert await db.scalar(select(ConversationRun.owner_generation)) == 2
    assert len(given) > before
    assert {words for told in given for _, words in told} == {asked_at(LAST_DAY, NEW_YORK)}


async def test_a_room_from_before_the_update_goes_on(
    work: RoomWork, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def none(*_: object) -> tuple[()]:
        return ()

    with monkeypatch.context() as before:
        before.setattr(settings, "basic_tools_v2", False)
        before.setattr(conversation_agent_context, "question_dates", none)
        attempt = await work.ask(TITLE)
    clock.now = NEW_YEAR
    await work.go_on(attempt, "하나 더 써 줘")

    first, second = work.wire.requests
    assert not _dates(first)
    assert _dates(second) == [asked_at(LAST_DAY, SEOUL), asked_at(NEW_YEAR, SEOUL)]
    assert not misfit_thinking(work.wire.requests)


def test_the_day_is_never_taken_for_personal_data(monkeypatch: pytest.MonkeyPatch) -> None:
    class Later(date):
        @classmethod
        def today(cls) -> date:
            return cls(2045, 1, 1)

    monkeypatch.setattr(birth, "date", Later)
    days = [LAST_DAY + timedelta(days=n, minutes=97 * n) for n in range(400)]
    said = [asked_at(day, SEOUL) for day in days]
    said += [asked_at(NEW_YEAR, zone) for zone in sorted(available_timezones())]
    assert [words for words in said if detect(words, list(PACKS))] == []
    assert detect("생년월일 2026-12-31", list(PACKS))


async def _ask_a_colleague(work: RoomWork) -> None:
    peer = {"target_id": str(work.scene.agents[1].id), "question": "지난달 자료를 찾아 줘"}
    work.wire.script = [[tool_use("ask_room_agent", peer)], [THINKING, text("찾았습니다.")]]
    await work.ask(TITLE, ends="interrupted")
    async with TestSession() as db:
        asked = await db.scalar(select(RoomPeerDelegation.id))
        assert asked
        child = await start_parked_peer_child(db, work.scene.actor, asked, authz=work.scene.authz)
        await db.commit()
    await work.run(child.id)


async def _start_again(work: RoomWork) -> None:
    work.wire.script = [[tool_use("no_such_tool", {})]]
    attempt = await work.ask(TITLE, ends="failed")
    async with TestSession() as db:
        failed = await db.get_one(RoomAssignment, attempt)
        asked = await db.get_one(RoomRequest, failed.request_id)
    retry = {"messageId": str(asked.message_id), "expectedVersion": failed.input_version}
    await work.send("room_retry", assignmentId=str(attempt), **retry)
    async with TestSession() as db:
        command = await db.scalar(
            select(RoomWorkCommand.id).where(RoomWorkCommand.operation == "retry")
        )
        assert command
        await advance_room_work_command(db, command, authz=work.scene.authz)
        await db.commit()
        renewed = await db.scalar(select(RoomAssignment.id).where(RoomAssignment.is_current))
    assert renewed and renewed != attempt
    await work.run(renewed)


async def _on_its_own(work: RoomWork) -> None:
    """An automation asks, nobody else does."""
    actor, room, agent = work.scene.actor, work.scene.room.id, work.scene.agents[0]
    async with TestSession() as db:
        for model in await db.scalars(select(Model)):
            model.cost_per_input_token = model.cost_per_output_token = Decimal(0)
        key = (await db.get_one(Agent, agent.id)).llm_credential_id
        assert key
        await db.commit()
        made = await room_automations.create(
            db,
            actor,
            room,
            RoomAutomationCreate(
                agent_id=agent.id,
                name="아침 정리",
                instruction=TITLE,
                allowed_credential_ids=[key],
                max_cost_usd=Decimal("1.00"),
                kind="webhook",
            ),
            work.scene.authz,
        )
        await db.commit()
        await room_automations.fire(
            db, actor, made.automation.id, "first", work.scene.authz, bearer=made.token
        )
        await db.commit()
        attempt = await db.scalar(select(RoomAssignment.id))
    assert attempt
    await work.run(attempt)


async def _opinions(work: RoomWork) -> None:
    await work.ask_for_opinions()


@pytest.mark.parametrize("asks", [_opinions, _ask_a_colleague, _start_again, _on_its_own])
async def test_every_kind_of_room_work_is_told_the_day(
    work: RoomWork, clock: Clock, monkeypatch: pytest.MonkeyPatch, asks: Any
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", asks is not _on_its_own)
    await asks(work)
    assert len(work.wire.requests) >= (1 if asks is _on_its_own else 2)
    for request in work.wire.requests:
        assert _dates(request)[-1] == texts(request)[-2] == asked_at(LAST_DAY, SEOUL)
