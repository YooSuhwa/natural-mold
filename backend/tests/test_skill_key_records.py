"""The ids of the keys a skill used are kept beside what a run was pinned to. A run that was pinned
before they were kept goes on as one that was pinned since."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app.authz.tool_definitions import DefinitionPin
from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import utc_now_naive
from app.models.team import Task
from app.services import conversation_run_worker
from app.services.conversation_run_recovery import recover_stale_chat_runs
from app.services.conversation_run_task_registry import RunTaskRegistry
from tests.anthropic_wire import THINKING, text, tool_use
from tests.claude_chat import ClaudeChat, _approval
from tests.claude_requests import texts
from tests.conftest import TestSession
from tests.test_instructions_on_every_path import _another, _save_key
from tests.test_request_prefix_chats import SALES, _use_prepared_runs
from tests.test_team_in_chats import REPORT, TELLS, WAITS, TeamChat, _helpers_talk, _says
from tests.test_team_in_chats import chat as chat
from tests.test_team_in_chats import completed_local_run as completed_local_run
from tests.test_team_in_chats import team as team
from tests.test_team_withdrawn_in_chats import SUMS_UP, prepared
from tests.test_team_withdrawn_rights_in_chats import _helper, _shown_and_told, link_skill

ASKS = {"question": "어느 분기인가요?", "options": ["3분기", "4분기"]}
began = pytest.mark.parametrize("named", [False, True], ids=["pinned before", "pinned since"])


@contextmanager
def _pinned(monkeypatch: pytest.MonkeyPatch, *, named: bool) -> Iterator[None]:
    """``named``: whether the runs that begin here keep the ids of the keys."""
    fields = DefinitionPin.fields
    with monkeypatch.context() as earlier:
        if not named:
            earlier.setattr(
                DefinitionPin,
                "fields",
                lambda pin: {"execution_definition": fields(pin)["execution_definition"]},
            )
        yield


async def _kept() -> list[dict[str, Any]]:
    """What the tasks of the team keep of a skill."""
    async with TestSession() as db:
        kept = [json.loads(one or "[]") for one in await db.scalars(select(Task.credential_refs))]
    return [pin for pins in kept for pin in pins if isinstance(pin, dict) and "version" in pin]


@began
async def test_another_server_goes_on_with_a_run_whose_skills_use_a_key(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    monkeypatch.setattr(settings, "chat_stream_retry_providers", ["anthropic"])
    await _use_prepared_runs(chat)
    helper = await chat.add_helper()
    await _save_key(chat, monkeypatch)
    async with TestSession() as db:
        agents = list(await db.scalars(select(Agent.id)))
    await link_skill(monkeypatch, *agents)
    chat = await _another(chat)
    asked, never = asyncio.Event(), asyncio.Event()

    async def silence() -> None:
        asked.set()
        await never.wait()

    chat.wire.meanwhile[0] = silence
    with _pinned(monkeypatch, named=named):
        lost = asyncio.create_task(chat.ask(SALES))
        async with asyncio.timeout(30):
            await asked.wait()
    assert (await chat.runs())[-1].recovery_runtime_digest
    other = RunTaskRegistry(worker_instance_id="another-server")
    task = {"subagent_type": helper, "description": "자료를 찾아 줘"}
    chat.wire.script = [
        [THINKING, tool_use("task", task, "toolu_task")],
        [THINKING, text("찾았습니다.")],
        [THINKING, text("백만 원입니다.")],
    ]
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

    run = await chat.last_run()
    assert (run.status, run.error_code, run.owner_generation) == ("completed", None, 2)


@prepared
@began
async def test_a_run_goes_on_after_its_question_with_the_report_of_a_skill_that_used_a_key(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    linked = await link_skill(monkeypatch, await _agent(team))
    team.told([THINKING, tool_use("ask_user", ASKS, "toolu_ask")])
    with _pinned(monkeypatch, named=named):
        assert (await team.chat.ask("시장 조사")).status == "interrupted"
    assert await team.states() == ["consumed"]
    (pin,) = await _kept()
    assert pin["resource_id"] == str(linked.skill)
    assert pin.get("keys") == ([str(linked.used)] if named else None)
    assert set(pin) <= {"kind", "resource_id", "version", "required", "keys"}

    team.chat.wire.script = [_says(SUMS_UP)]
    answer = {"type": "respond", "message": "3분기"}
    assert (await team.chat.resume(answer)).status == "completed"
    assert await _shown_and_told(team)


@prepared
@began
async def test_a_helper_goes_on_after_an_approval_with_a_skill_that_used_a_key(
    team: TeamChat, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    helper = await _agent(team)
    await link_skill(monkeypatch, helper)
    async with TestSession() as db:
        asks = [_approval(["current_datetime"])]
        await db.execute(update(Agent).where(Agent.id == helper).values(middleware_configs=asks))
        await db.commit()
    _helpers_talk(monkeypatch)
    work = [{"subagent_type": team.helper, "description": words} for words in (TELLS, WAITS)]
    tasks = [tool_use("task", one, f"toolu_task{at}") for at, one in enumerate(work)]
    team.chat.wire.script = [[THINKING, *tasks]]
    with _pinned(monkeypatch, named=named):
        assert (await team.chat.ask("시장 조사")).status == "interrupted"
    assert await team.states() == ["consumed"]
    assert (await team.chat.resume({"type": "approve"})).status == "completed"
    told = ["".join(texts(one)) for one in team.chat.requests]
    assert REPORT in [said for said in told if WAITS in said][-1]


async def _agent(team: TeamChat) -> UUID:
    async with TestSession() as db:
        return (await _helper(db, team)).id
