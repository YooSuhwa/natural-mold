"""What an agent is told where no one chats with it: a schedule, an app and a workflow step."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from app.agent_api import prepared_execution, service
from app.agent_runtime import schedule_stop, trigger_executor
from app.agent_runtime.runtime.instructions import _SAVE, _SEARCH, COMMON
from app.agent_runtime.runtime_policy import (
    ReferencePolicyV1,
    RuntimePolicyV1,
    runtime_policy_to_json,
)
from app.agent_runtime.structured_output import OUTPUT_TOOL
from app.agent_runtime.trigger_calendar import capture, firing_scope
from app.config import settings
from app.conversation_runs import site
from app.jobs import registry
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.memory import UserMemorySettings
from app.models.workflow import WorkflowRun
from app.schemas.agent_api import AgentApiKeyCreate, AgentDeploymentCreate
from app.schemas.conversation_gate import DetectionAction
from app.services import prepared_trigger_entry
from app.services.conversation_run_worker import get_run_task_registry
from tests.anthropic_wire import THINKING, text, tool_use
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.claude_chat import Answer, ClaudeChat
from tests.claude_requests import Request, misfit_thinking
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_approval_inbox import _url
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_instructions_on_every_path import (
    DATE,
    EARLIER,
    NAME,
    ZONE,
    _parts,
    _save_key,
    _told,
    everywhere,
)
from tests.test_instructions_on_every_path import named as named
from tests.test_request_prefix_chats import chat as chat
from tests.test_workflow_runs import _job, _start, publish

ANSWER_LINE = "- 마지막 답: 글로 적지 않고 WorkflowOutput 도구를 호출해 전달"
ASKED = {"messages": [{"role": "user", "content": "지난 티켓을 정리해 주세요."}]}
CHAT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
WAITS = [THINKING, tool_use("current_datetime", {}, "toolu_date")]
PATHS = ("schedule", "stopping_schedule", "app", "app_stream", "app_openai", "workflow")

type Run = Callable[..., Awaitable[None]]


@pytest.fixture
async def alone(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, completed_local_run: None
) -> ClaudeChat:
    """The agent of the chat, which may run prepared and waits for its owner in the inbox."""
    for module in (trigger_executor, schedule_stop):
        monkeypatch.setattr(module, "async_session", TestSession)
    leases = tmp_path / "leases"
    monkeypatch.setattr(prepared_trigger_entry, "prepared_run_root_base", lambda: leases)
    seams = prepared_execution.PreparedApiSeams(None, run_root_base=leases)
    monkeypatch.setattr(prepared_execution, "SEAMS", seams)
    monkeypatch.setattr(registry, "_TYPES", dict(registry._TYPES))
    monkeypatch.setattr(site, "_seen", {})
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    policy = RuntimePolicyV1(version=1, reference=ReferencePolicyV1(past_conversations=False))
    async with TestSession() as db:
        (await db.get_one(Agent, chat.agent_id)).runtime_policy = runtime_policy_to_json(policy)
        await db.commit()
    await _save_key(chat, monkeypatch)
    return chat


async def _schedule(chat: ClaudeChat, condition: str | None) -> Run:
    async with TestSession() as db:
        row = AgentTrigger(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_id=chat.agent_id,
            user_id=TEST_USER_ID,
            trigger_type="interval",
            schedule_config={"interval_minutes": 10},
            input_message="지난 티켓을 정리해 주세요.",
            status="active",
            run_count=0,
            stop_condition=condition,
            approval_policy="inbox",
        )
        db.add(row)
        await db.commit()

    async def run(*, manual: bool = False) -> None:
        with firing_scope(capture(datetime.now(UTC), {"timezone": ZONE}, manual=manual)):
            await trigger_executor.execute_trigger(str(row.id), force=manual)

    return run


async def _app(chat: ClaudeChat, path: str) -> Run:
    async with TestSession() as db:
        owner = unit_context(TEST_USER_ID)
        deployed = AgentDeploymentCreate(agent_id=chat.agent_id, approval_policy="inbox")
        deployment = await service.create_deployment(db, owner, deployed)
        agent = deployment.public_id
        wanted = AgentApiKeyCreate(
            name="앱", scopes=["invoke", "stream", "read"], deployment_ids=[deployment.id]
        )
        _, secret = await service.create_api_key(db, owner, wanted)
    url, body = {
        "app": ("/v1/runs/wait", {"agent_id": agent, "input": ASKED}),
        "app_stream": ("/v1/runs/stream", {"agent_id": agent, "input": ASKED}),
        "app_openai": ("/v1/chat/completions", {"model": agent, **ASKED}),
    }[path]

    async def run(**_: Any) -> None:
        headers = {"Authorization": f"Bearer {secret}"}
        sent = await chat.client.post(url, headers=headers, json=body)
        assert sent.status_code in (200, 202), sent.text

    return run


async def _workflow(chat: ClaudeChat) -> Run:
    flow = await publish(chat.client, chat.agent_id)

    async def run(**_: Any) -> None:
        await _job((await _start(chat.client, flow))["id"])

    return run


async def _runner(chat: ClaudeChat, path: str) -> Run:
    if path == "workflow":
        return await _workflow(chat)
    if path.startswith("app"):
        return await _app(chat, path)
    return await _schedule(chat, "새 티켓이 없으면" if path == "stopping_schedule" else None)


def _last(path: str) -> Answer:
    if path == "workflow":
        answer = {"category": "bug", "urgent": False}
        return [THINKING, tool_use(OUTPUT_TOOL, answer, "toolu_answer")]
    return [THINKING, text("정리했습니다.")]


async def _approve(chat: ClaudeChat) -> None:
    async with TestSession() as db:
        waiting = select(ApprovalRequest).where(ApprovalRequest.status == "pending")
        (row,) = (await db.scalars(waiting)).all()
    sent = await chat.client.post(_url(row), json={"decisions": [{"type": "approve"}]})
    assert sent.status_code == 200, sent.text
    runs = get_run_task_registry()
    async with asyncio.timeout(30):
        await asyncio.gather(*(task for one in runs.active_run_ids() if (task := runs.get(one))))
    async with TestSession() as db:
        unfinished = select(WorkflowRun.id).where(WorkflowRun.status != "completed")
        steps = (await db.scalars(unfinished)).all()
    for step in steps:
        await _job(str(step))


async def _paths() -> set[str]:
    """How the runs were prepared, once all of them are done."""
    async with TestSession() as db:
        runs = (await db.scalars(select(ConversationRun))).all()
        flows = (await db.scalars(select(WorkflowRun))).all()
    continued = {run.parent_run_id for run in runs}
    for run in runs:
        assert run.status == "completed" or run.id in continued, (run.status, run.error_code)
    for flow in flows:
        assert flow.status == "completed", (flow.status, flow.error_message)
    return {run.llm_path or "ordinary" for run in runs}


def _without_ids(request: Request) -> str:
    return CHAT_ID.sub("-", _told(request))


def _tools(request: Request) -> set[str]:
    return {tool["name"] for tool in request["tools"]}


@everywhere
@pytest.mark.parametrize("path", PATHS)
async def test_every_run_is_told_the_same_and_no_date(
    alone: ClaudeChat, named: None, monkeypatch: pytest.MonkeyPatch, path: str, prepared: bool
) -> None:
    """The owner starts the second run of a schedule by hand."""
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared)
    task = {"subagent_type": await alone.add_helper(), "description": "자료를 찾아 줘"}
    handed = [THINKING, tool_use("task", task, "toolu_task")]
    run = await _runner(alone, path)
    for manual in (False, True):
        alone.wire.script = [handed, [THINKING, text("찾았습니다.")], _last(path)]
        await run(manual=manual)
    assert await _paths() == {"lease" if prepared and path != "workflow" else "ordinary"}

    asked, helper, answered, asked_again, helper_again, answered_again = alone.requests
    assert "자료를 찾는 도우미" in _told(helper)
    zone = ZONE if "schedule" in path else "Asia/Seoul"
    for first, *others in (
        [asked, answered, asked_again, answered_again],
        [helper, helper_again],
    ):
        fixed, own = _parts(first)
        for request in others:
            assert request["tools"] == first["tools"]
            assert _parts(request)[0] == fixed and _without_ids(request) == _without_ids(first)
        assert fixed.count(COMMON) == 1 and not DATE.search(fixed + own)
        assert f"\n- 시간대: {zone}\n" in f"{own}\n" and NAME not in fixed + own
        assert {"current_datetime", "resolve_relative_date"} <= _tools(first)
        assert own.count(ANSWER_LINE) == (OUTPUT_TOOL in _tools(first))
    assert (OUTPUT_TOOL in _tools(asked)) is (path == "workflow")
    assert ("## 예약 멈춤 조건" in _told(asked)) is (path == "stopping_schedule")


@pytest.mark.parametrize("path", ["stopping_schedule", "app"])
async def test_a_run_that_changes_paths_is_told_the_same(
    alone: ClaudeChat, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    run = await _runner(alone, path)
    for prepared in (True, False):
        monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared)
        await run()
    assert await _paths() == {"lease", "ordinary"}
    assert len({_without_ids(request).replace(_SEARCH, "") for request in alone.requests}) == 1


@pytest.mark.parametrize(
    ("path", "prepared", "saving", "memory"),
    [
        ("schedule", False, "off", "이 에이전트. 저장: 하지 않음"),
        ("schedule", True, "off", "이 에이전트. 저장: 하지 않음"),
        ("schedule", False, "auto", "이 에이전트. 저장: 이 에이전트"),
        ("workflow", False, "auto", "이 에이전트. 저장: 하지 않음"),
        ("app", False, "auto", None),
        ("app", True, "auto", None),
    ],
)
async def test_a_run_is_told_only_about_the_memories_it_can_use(
    alone: ClaudeChat,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    prepared: bool,
    saving: str,
    memory: str | None,
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared)
    async with TestSession() as db:
        mine = await db.get_one(UserMemorySettings, TEST_USER_ID)
        mine.trigger_memory_write_policy = saving
        await db.commit()
    alone.wire.script = [_last(path)]
    await (await _runner(alone, path))()
    assert await _paths() == {"lease" if prepared else "ordinary"}

    [request] = alone.requests
    fixed, own = _parts(request)
    assert ("## 기억" in fixed) is ("읽는 기억" in own) is (memory is not None)
    assert memory is None or f"\n- 읽는 기억: {memory}" in own
    assert (_SAVE in fixed) is ("save_agent_memory" in _tools(request)) is ("저장: 이" in own)
    assert (_SEARCH in fixed) is ("search_memory" in _tools(request))
    assert "save_user_memory" not in _tools(request)


@pytest.mark.parametrize("action", [None, "redact", "block"])
async def test_a_run_from_a_channel_is_told_nothing_about_memory(
    alone: ClaudeChat, action: DetectionAction | None
) -> None:
    await alone.ask_before("current_datetime")
    await (await _app(alone, "app"))()
    async with TestSession() as db:
        (run,) = (await db.scalars(select(ConversationRun))).all()
        run.run_source = "CHANNEL"
        await db.commit()
    if action:
        await alone.protect(action)
    await _approve(alone)
    await _paths()

    before, after = alone.requests
    assert _told(after) == _told(before) and after["tools"] == before["tools"]
    assert "기억:" not in _parts(after)[1] and "## 기억" not in _told(after)


@pytest.mark.parametrize("path", ["stopping_schedule", "app", "workflow"])
async def test_a_run_that_waited_since_before_the_update_goes_on(
    alone: ClaudeChat, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    await alone.ask_before("current_datetime")
    run = await _runner(alone, path)
    alone.wire.script = [WAITS, _last(path), WAITS, _last(path)]
    with monkeypatch.context() as before:

        def told(prompt: str, *, thread_id: str, **_: Any) -> str:
            return EARLIER.format(prompt=prompt, thread_id=thread_id)

        before.setattr("app.agent_runtime.runtime.instructions.run_instructions", told)
        await run()
    await _approve(alone)
    await run()
    await _approve(alone)
    await _paths()

    earlier, *after = alone.requests
    assert DATE.search(_told(earlier)) and len(after) == 3
    assert len({_without_ids(request) for request in after}) == 1
    assert all(request["tools"] == after[0]["tools"] for request in after)
    assert _told(after[0]).count(COMMON) == 1 and not DATE.search(_told(after[0]))
    assert (ANSWER_LINE in _told(after[0])) is (path == "workflow")
    assert not misfit_thinking(alone.requests[:2])


@everywhere
@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("path", ["stopping_schedule", "app", "workflow"])
async def test_runs_end_for_a_company_that_checks_personal_data(
    alone: ClaudeChat,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    action: DetectionAction,
    prepared: bool,
) -> None:
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", prepared)
    if not prepared:
        await alone.ask_before("current_datetime")
    await alone.protect(action)
    run = await _runner(alone, path)
    alone.wire.script = [WAITS, _last(path), WAITS, _last(path)]
    for _ in range(2):
        await run()
        if not prepared:
            await _approve(alone)
    await _paths()

    first, *others = alone.requests
    assert len(others) == 3 and _told(first).count(COMMON) == 1
    assert {_without_ids(request) for request in others} == {_without_ids(first)}
