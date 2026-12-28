"""Background work an agent starts, and the result its conversation is given.

The parent conversation gets the end of each task once, whether it is idle, working or
waiting for the user's decision. A follow-up reaches the subagent without dropping an
approval it waits for.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import wraps
from typing import cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.deep_agent_factory import _child_tools
from app.agent_runtime.e2e_scripted_model import plain_tool_results
from app.agent_runtime.runtime_config import AgentConfig, AsyncSubagentTarget
from app.agent_runtime.runtime_policy import RuntimePolicyV1
from app.async_tasks import AsyncTaskTool, results, service
from app.async_tasks.service import TaskRefused, TaskScope
from app.async_tasks.tools import (
    ASYNC_TASK_TOOL_NAMES,
    async_task_tools_for_run,
    build_async_task_tools,
)
from app.config import settings
from app.feature_settings import (
    AGENTS_ASYNC_SUBAGENTS,
    ASYNC_MAX_CONCURRENT,
    ASYNC_MAX_MINUTES,
    ASYNC_MAX_OPEN,
    CHAT_WORK_NOTIFICATIONS,
    REGISTRY,
    Setting,
    Stored,
    decide,
)
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob
from app.models.memory import AgentMemorySettings
from app.models.model import Model
from app.services import conversation_run_queue_service
from app.services.agent_execution_acceptance import (
    OwnedExecutionRequest,
    admit_chat_execution,
)
from app.services.conversation_agent_context import async_subagent_targets
from app.services.conversation_run_state import request_cancel_run, transition_run
from app.services.conversation_run_steer_rollover import reconcile_terminal_steers
from app.services.conversation_run_steers import (
    claim_steers_for_model,
    get_conversation_steer_watermarks,
    review_held_steers,
)
from app.services.independent_job_runs import current_job_run
from app.services.independent_jobs import jobs_allowed
from app.tools.risk import ToolRiskLevel, get_tool_risk
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.feature_setting_helpers import company_allows_independent_work
from tests.test_agent_lifecycle_run_ownership import _seed_execution_tree

OWNER = unit_context(TEST_USER_ID)
ANSWER = "국내 업체 세 곳을 비교했습니다."


@dataclass(frozen=True)
class Parent:
    scope: TaskScope
    target: AsyncSubagentTarget
    run_id: uuid.UUID


@pytest.fixture(autouse=True)
def background_work_on(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    return enable_background_work(monkeypatch)


def enable_background_work(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    for flag in (
        "inbox_agent_sources_enabled",
        "independent_chat_jobs_enabled",
        "chat_work_notifications_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(results, "task_answer", AsyncMock(return_value=ANSWER))
    dispatch = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.dispatch_next_for_conversation", dispatch
    )
    return dispatch


async def _parent_run(db: AsyncSession, conversation: Conversation) -> ConversationRun:
    assert conversation.agent_id is not None
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=conversation.id,
            root_agent_id=conversation.agent_id,
            context=OWNER,
            source="chat",
            input_preview="부모 조사",
        ),
    )
    run = await db.get(ConversationRun, accepted.run_id)
    assert run is not None
    await transition_run(db, run, "running", worker_instance_id="parent")
    await db.commit()
    return run


@pytest.fixture
async def parent(db: AsyncSession) -> Parent:
    _root, child, conversation = await _seed_execution_tree(db)
    model = await db.get(Model, child.model_id)
    assert model is not None
    model.provider = "openai_compatible"
    child.runtime_policy = {"version": 1}
    db.add(AgentMemorySettings(agent_id=child.id, memory_policy_override="off"))
    await db.commit()
    run = await _parent_run(db, conversation)
    return Parent(
        TaskScope(OWNER, conversation.id, run.id),
        AsyncSubagentTarget(str(child.id), "child", "Compares vendors."),
        run.id,
    )


async def _start(
    db: AsyncSession, parent: Parent, call: str = "call-1", **target: object
) -> IndependentChatJob:
    view, _created = await service.start_task(
        db, parent.scope, replace(parent.target, **target), "업체 세 곳을 비교해 줘", call
    )
    await db.commit()
    return view.job


async def _run(db: AsyncSession, run_id: uuid.UUID) -> ConversationRun:
    run = await db.get(ConversationRun, run_id, populate_existing=True)
    assert run is not None
    return run


async def _end(
    db: AsyncSession, run_id: uuid.UUID, status: str = "completed", **more: object
) -> None:
    run = await _run(db, run_id)
    if run.status == "queued":
        await transition_run(db, run, "running", worker_instance_id="child")
    if status == "canceled" and run.status == "running":
        await request_cancel_run(db, run)
        more = {"cancellation_ack_worker_id": run.worker_instance_id, **more}
    await transition_run(db, run, status, **more)  # type: ignore[arg-type]
    await db.commit()


async def _inbox(
    db: AsyncSession, conversation_id: uuid.UUID
) -> tuple[list[ConversationRunInput], list[ConversationRunSteer]]:
    inputs = await db.scalars(
        select(ConversationRunInput).where(
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.source == "subagent_result",
        )
    )
    steers = await db.scalars(
        select(ConversationRunSteer).where(
            ConversationRunSteer.conversation_id == conversation_id,
            ConversationRunSteer.source == "subagent_result",
        )
    )
    return list(inputs), list(steers)


@pytest.mark.usefixtures("each_company")
async def test_a_tool_call_starts_one_task_whose_run_waits_for_a_worker(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_runs import site
    from app.models.job import Job
    from app.services.conversation_run_queue_worker import _session_factory

    monkeypatch.setattr(site, "run_worker_alive", AsyncMock(return_value=False))
    job = await _start(db, parent)
    again = await _start(db, parent)

    assert again.id == job.id
    assert (job.origin, job.tool_call_id, job.notify_parent, job.result_owed) == (
        "agent",
        "call-1",
        True,
        True,
    )
    assert job.request_id == service.request_id(parent.run_id, "call-1")
    child = await _run(db, job.child_run_id)
    assert (child.status, child.conversation_id) == ("queued", job.child_conversation_id)
    started = await db.scalar(
        select(ConversationRunInput).where(ConversationRunInput.run_id == child.id)
    )
    assert started is not None and started.status == "claimed"
    handed = (await db.scalars(select(Job).where(Job.type == site.RUN_JOB))).one()
    assert handed.payload == {"run_id": str(child.id), "input_id": str(started.id)}
    assert await site.runs_held_by_workers(db, [child.id], _session_factory()) == {child.id}
    await db.delete(handed)
    await db.commit()
    from app.services.conversation_run_queue_worker import launch_claimed_input

    assert await launch_claimed_input(started.id) is None
    repaired = (await db.scalars(select(Job).where(Job.type == site.RUN_JOB))).one()
    assert repaired.payload == {"run_id": str(child.id), "input_id": str(started.id)}
    (view,) = await service.list_tasks(db, parent.scope)
    assert (view.job.id, view.status) == (job.id, "pending")


async def test_an_agent_starts_only_as_many_tasks_as_its_organization_allows(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = REGISTRY[ASYNC_MAX_OPEN]
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        ASYNC_MAX_OPEN,
        replace(limit, defaults={"personal": "1", "company": "1"}),
    )
    first = await _start(db, parent)

    with pytest.raises(TaskRefused, match="limit"):
        await _start(db, parent, call="call-2")

    await _end(db, first.child_run_id)
    assert (await _start(db, parent, call="call-2")).id != first.id


async def test_one_child_waiting_for_approval_does_not_hold_nine_sibling_results(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = REGISTRY[ASYNC_MAX_CONCURRENT]
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        ASYNC_MAX_CONCURRENT,
        replace(limit, defaults={"personal": "10", "company": "10"}),
    )
    jobs = [await _start(db, parent, call=f"research-{index}") for index in range(10)]
    waiting, *siblings = jobs
    await _end(db, waiting.child_run_id, "interrupted", interrupt_id="review")
    for sibling in siblings:
        await _end(db, sibling.child_run_id)
        await results.deliver_job_result(sibling.id, OWNER)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert inputs == [] and len(steers) == len(siblings)
    assert {row.sender_task_id for row in steers} == {job.id for job in siblings}
    assert all(row.run_id == parent.run_id and row.status == "pending" for row in steers)
    assert (await _run(db, parent.run_id)).status == "running"
    assert (await _run(db, waiting.child_run_id)).status == "interrupted"


@pytest.mark.usefixtures("each_company")
@pytest.mark.parametrize("state", ["idle", "working", "waiting"])
async def test_the_parent_is_given_the_result_once_whatever_it_is_doing(
    db: AsyncSession, parent: Parent, background_work_on: AsyncMock, state: str
) -> None:
    job = await _start(db, parent)
    if state == "idle":
        await _end(db, parent.run_id)
    elif state == "waiting":
        await _end(db, parent.run_id, "interrupted", interrupt_id="A")
    await _end(db, job.child_run_id)

    await results.deliver_job_result(job.id, OWNER)
    await results.deliver_job_result(job.id, OWNER)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    await db.refresh(job)
    assert (job.result_owed, job.result_delivered_run_id) == (False, job.child_run_id)
    if state == "idle":
        (queued,) = inputs
        assert steers == [] and queued.status == "pending"
        text = cast("list[dict[str, str]]", queued.input_payload["messages"])[0]["content"]
        assert (queued.sender_task_id, queued.sender_run_id) == (job.id, job.child_run_id)
        background_work_on.assert_awaited_once_with(parent.scope.conversation_id)
    else:
        (given,) = steers
        assert inputs == [] and given.run_id == parent.run_id
        assert given.status == ("pending" if state == "working" else "held")
        text = given.text
        background_work_on.assert_not_awaited()
    assert text.startswith("An async subagent task you started has an update.")
    assert f"<task-id>{job.id}</task-id>" in text and "<status>success</status>" in text
    assert ANSWER in text


async def test_a_subagent_set_to_leave_only_a_notice_gives_the_parent_nothing(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent, notify_parent=False)
    await _end(db, job.child_run_id)

    await results.deliver_job_result(job.id, OWNER)

    await db.refresh(job)
    assert await _inbox(db, parent.scope.conversation_id) == ([], [])
    assert job.result_owed is False


@pytest.mark.parametrize(
    ("ended", "status"), [("failed", "error"), ("canceled", "cancelled"), ("stale", "error")]
)
async def test_a_run_that_did_not_finish_is_reported_as_what_happened(
    db: AsyncSession, parent: Parent, ended: str, status: str
) -> None:
    job = await _start(db, parent)
    await _end(db, job.child_run_id, ended)

    await results.deliver_job_result(job.id, OWNER)

    _inputs, (given,) = await _inbox(db, parent.scope.conversation_id)
    assert f"<status>{status}</status>" in given.text and ANSWER not in given.text


async def test_a_follow_up_reaches_the_working_subagent_at_its_next_model_call(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent)
    child = await _run(db, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="child")
    await db.commit()

    view, receipt, stopped = await service.update_task(
        db, parent.scope, job.id, "2024년 자료만 써", "call-2"
    )
    await db.commit()

    assert (view.job.id, receipt.placement, stopped) == (job.id, "running", None)
    given = receipt.given
    assert (given.source, given.run_id, given.sender_task_id) == (
        "parent_instruction",
        child.id,
        job.id,
    )
    assert given.text.startswith("The agent that started this task sent a follow-up")
    claimed = await claim_steers_for_model(
        db, conversation_id=job.child_conversation_id, run_id=child.id
    )
    assert [row.id for row in claimed] == [given.id]


async def test_a_follow_up_never_drops_the_approval_a_subagent_waits_for(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent, update_strategy="interrupt")
    await _end(db, job.child_run_id, "interrupted", interrupt_id="A")

    _view, receipt, stopped = await service.update_task(
        db, parent.scope, job.id, "표로 정리해", "call-2"
    )
    await db.commit()

    child = await _run(db, job.child_run_id)
    assert (receipt.placement, stopped) == ("held", None)
    assert (child.status, child.interrupt_id, child.cancel_requested_at) == (
        "interrupted",
        "A",
        None,
    )
    assert receipt.given.approval_run_id == child.id
    tools = {tool.name: tool for tool in build_async_task_tools(parent.scope, (parent.target,))}
    status = await tools["check_async_task"].ainvoke({"task_id": str(job.id)})
    for text in (tools["start_async_task"].description, status):
        assert "subagent's conversation" in text and "approval inbox" in text
    queued = await db.scalars(
        select(ConversationRunInput.id).where(
            ConversationRunInput.conversation_id == job.child_conversation_id,
            ConversationRunInput.status == "pending",
        )
    )
    assert list(queued) == []


@pytest.mark.usefixtures("each_company")
async def test_a_follow_up_after_the_subagent_ended_continues_the_same_task(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent)
    await _end(db, job.child_run_id)
    await results.deliver_job_result(job.id, OWNER)

    _view, receipt, _stopped = await service.update_task(
        db, parent.scope, job.id, "가격도 비교해", "call-2"
    )
    await db.commit()

    assert receipt.placement == "next_run" and receipt.queued.sender_task_id == job.id
    await db.refresh(job)
    assert job.result_owed is True
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=job.child_conversation_id, context=OWNER
    )
    await db.commit()
    assert claimed is not None and claimed.input.id == receipt.queued.id
    current = await current_job_run(db, job, OWNER)
    assert current is not None and current.id == claimed.run.id != job.child_run_id
    (view,) = await service.list_tasks(db, parent.scope)
    assert (view.job.id, view.status) == (job.id, "pending")

    await _end(db, claimed.run.id)
    await results.deliver_job_result(job.id, OWNER)
    await db.refresh(job)
    assert job.result_delivered_run_id == claimed.run.id
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 2


async def test_an_earlier_runs_result_is_not_presented_as_the_follow_ups_answer(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent)
    await _end(db, job.child_run_id)
    await service.update_task(db, parent.scope, job.id, "가격도 비교해", "call-2")
    await db.commit()

    async with db.begin_nested():
        receipt = await results.deliver_result(db, job, OWNER)
    await db.commit()

    assert receipt is not None
    assert "from an earlier run of this task" in receipt.given.text
    assert "not the result of the follow-up" in receipt.given.text


async def test_the_follow_ups_own_result_is_delivered_after_the_earlier_one(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent)
    await _end(db, job.child_run_id)
    await service.update_task(db, parent.scope, job.id, "가격도 비교해", "call-2")
    await db.commit()
    await results.deliver_job_result(job.id, OWNER)
    await db.refresh(job)
    assert job.result_owed is True and job.result_delivered_run_id == job.child_run_id

    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=job.child_conversation_id, context=OWNER
    )
    await db.commit()
    assert claimed is not None
    await _end(db, claimed.run.id)
    await results.deliver_job_result(job.id, OWNER)

    await db.refresh(job)
    assert (job.result_owed, job.result_delivered_run_id) == (False, claimed.run.id)
    _inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert ["earlier run" in row.text for row in sorted(steers, key=lambda r: r.sequence)] == [
        True,
        False,
    ]


async def test_a_stopped_task_does_not_start_again_for_a_follow_up_it_never_took(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent)
    child = await _run(db, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="child")
    await db.commit()
    _view, receipt, _stopped = await service.update_task(
        db, parent.scope, job.id, "2024년 자료만 써", "call-2"
    )
    await db.commit()

    await service.cancel_task(db, parent.scope, job.id)
    await db.commit()
    await _end(db, child.id, "canceled", cancellation_ack_worker_id="child")
    await reconcile_terminal_steers(
        db, conversation_id=job.child_conversation_id, run_id=child.id, context=OWNER
    )
    await db.commit()

    await db.refresh(receipt.given)
    assert receipt.given.status == "needs_review"
    assert (
        await conversation_run_queue_service.claim_next_input(
            db, conversation_id=job.child_conversation_id, context=OWNER
        )
        is None
    )
    runs = await db.scalars(
        select(ConversationRun.id).where(
            ConversationRun.conversation_id == job.child_conversation_id
        )
    )
    assert list(runs) == [child.id]


async def test_a_task_takes_as_many_follow_ups_as_its_parent_sends(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_auto_run_limit", 2)
    job = await _start(db, parent)
    await _end(db, job.child_run_id)
    for index in range(4):
        _view, receipt, _stopped = await service.update_task(
            db, parent.scope, job.id, f"보완 {index}", f"call-{index + 2}"
        )
        await db.commit()
        claimed = await conversation_run_queue_service.claim_next_input(
            db, conversation_id=job.child_conversation_id, context=OWNER
        )
        await db.commit()
        assert claimed is not None and claimed.input.id == receipt.queued.id
        await _end(db, claimed.run.id)


async def test_repeating_an_interrupting_follow_up_does_not_stop_the_run_that_took_it(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent, update_strategy="interrupt")
    child = await _run(db, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="child")
    await db.commit()
    _view, first, stopped = await service.update_task(
        db, parent.scope, job.id, "처음부터 다시", "call-2"
    )
    await db.commit()
    assert stopped == child.id

    _view, again, stopped_again = await service.update_task(
        db, parent.scope, job.id, "처음부터 다시", "call-2"
    )

    assert (again.created, again.given.id, stopped_again) == (False, first.given.id, None)


async def test_a_result_held_for_an_approval_that_ends_undecided_is_not_lost(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent)
    await _end(db, parent.run_id, "interrupted", interrupt_id="A")
    await _end(db, job.child_run_id)
    await results.deliver_job_result(job.id, OWNER)
    _inputs, (held,) = await _inbox(db, parent.scope.conversation_id)
    assert held.status == "held"

    await review_held_steers(db, parent.run_id, "A")
    await db.commit()
    await db.refresh(held)
    assert held.status == "pending"
    watermarks = await get_conversation_steer_watermarks(db, parent.scope.conversation_id)
    assert (watermarks.latest_received, watermarks.has_unresolved) == (0, False)


async def test_interrupting_stops_the_subagent_and_keeps_the_follow_up_for_its_next_run(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent, update_strategy="interrupt")
    child = await _run(db, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="child")
    await db.commit()

    _view, receipt, stopped = await service.update_task(
        db, parent.scope, job.id, "처음부터 다시", "call-2"
    )
    await db.commit()

    child = await _run(db, job.child_run_id)
    assert stopped == child.id and child.cancel_requested_at is not None
    await db.refresh(job)
    assert job.cancel_requested_at is None and receipt.given.status == "pending"


async def test_a_cancelled_task_gives_its_parent_no_result(
    db: AsyncSession, parent: Parent
) -> None:
    job = await _start(db, parent)
    child = await _run(db, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="child")
    await db.commit()

    view, stopped = await service.cancel_task(db, parent.scope, job.id)
    await db.commit()
    await _end(db, child.id, "canceled", cancellation_ack_worker_id="child")
    await results.deliver_job_result(job.id, OWNER)

    assert stopped == child.id and view.job.cancel_requested_at is not None
    assert await _inbox(db, parent.scope.conversation_id) == ([], [])
    with pytest.raises(TaskRefused, match="stopped"):
        await service.update_task(db, parent.scope, job.id, "계속해", "call-3")


async def test_a_task_that_runs_too_long_is_stopped_and_reported_as_a_timeout(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = REGISTRY[ASYNC_MAX_MINUTES]
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        ASYNC_MAX_MINUTES,
        replace(limit, defaults={"personal": "10", "company": "10"}),
    )
    job = await _start(db, parent)
    child = await _run(db, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="child")
    await db.commit()

    await results._stop_overdue(db, job, OWNER)
    await db.commit()
    assert job.timed_out_at is None and child.cancel_requested_at is None

    child.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=11)
    await db.commit()
    await results._stop_overdue(db, job, OWNER)
    await db.commit()
    child = await _run(db, child.id)
    assert job.timed_out_at is not None and child.cancel_requested_at is not None

    await _end(db, child.id, "canceled", cancellation_ack_worker_id="child")
    await results.deliver_job_result(job.id, OWNER)
    _inputs, (given,) = await _inbox(db, parent.scope.conversation_id)
    assert "<status>timeout</status>" in given.text
    (view,) = await service.list_tasks(db, parent.scope)
    assert view.status == "timeout"


async def test_the_tools_speak_for_the_run_and_refuse_what_is_not_theirs(
    db: AsyncSession, parent: Parent
) -> None:
    tools = {tool.name: tool for tool in build_async_task_tools(parent.scope, (parent.target,))}
    assert set(tools) == ASYNC_TASK_TOOL_NAMES
    assert {
        name
        for name, tool in tools.items()
        if get_tool_risk(tool).risk_level == ToolRiskLevel.WRITE_INTERNAL
    } == {"start_async_task", "update_async_task", "cancel_async_task"}
    assert all(isinstance(tool, AsyncTaskTool) for tool in tools.values())
    assert _child_tools(list(tools.values())) == []
    assert "- child: Compares vendors." in tools["start_async_task"].description

    unknown = await tools["start_async_task"].coroutine(  # type: ignore[misc]
        description="x", subagent_type="other", tool_call_id="c0"
    )
    assert "Unknown async subagent type `other`" in unknown and "`child`" in unknown

    started = await tools["start_async_task"].coroutine(  # type: ignore[misc]
        description="업체 비교", subagent_type="child", tool_call_id="c1"
    )
    task_id = started.removeprefix("Launched async subagent. task_id: ")
    assert uuid.UUID(task_id)
    listed = await tools["list_async_tasks"].coroutine(status_filter="pending")  # type: ignore[misc]
    assert task_id in listed and "status: pending" in listed
    assert "No async subagent tasks" in await tools["list_async_tasks"].coroutine(  # type: ignore[misc]
        status_filter="success"
    )
    for name, args in (
        ("check_async_task", {"task_id": str(uuid.uuid4())}),
        ("check_async_task", {"task_id": "not-an-id"}),
        ("cancel_async_task", {"task_id": str(uuid.uuid4())}),
        ("update_async_task", {"task_id": str(uuid.uuid4()), "message": "x", "tool_call_id": "c2"}),
    ):
        answer = await tools[name].coroutine(**args)  # type: ignore[misc]
        assert "task" in answer.lower() and task_id not in answer


async def test_a_run_gets_the_tools_only_with_subagents_it_may_start(parent: Parent) -> None:
    cfg = AgentConfig(
        provider="openai",
        model_name="m",
        api_key="k",
        base_url=None,
        system_prompt="s",
        tools_config=[],
        thread_id=str(parent.scope.conversation_id),
        org_context=OWNER,
        user_id=str(OWNER.user_id),
    )
    assert async_task_tools_for_run(cfg, str(parent.run_id)) == []
    cfg.async_subagents = (parent.target,)
    assert len(async_task_tools_for_run(cfg, str(parent.run_id))) == 5
    assert async_task_tools_for_run(cfg, None) == []


async def test_only_an_ordinary_conversation_names_subagents_to_start(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = await db.get(Conversation, parent.scope.conversation_id)
    assert conversation is not None
    agent_id = parent.target.agent_id
    spec = {"name": "child", "description": "Compares vendors.", "_moldy_actor_id": agent_id}
    other = {"name": "other", "description": "", "_moldy_actor_id": str(uuid.uuid4())}
    policy = RuntimePolicyV1.model_validate(
        {
            "version": 1,
            "async_subagents": {
                "agents": {agent_id: {"notify_parent": False, "update_strategy": "interrupt"}}
            },
        }
    )

    targets = await async_subagent_targets(db, conversation, OWNER, policy, [spec, other])

    assert targets == (
        AsyncSubagentTarget(agent_id, "child", "Compares vendors.", False, "interrupt"),
    )
    plain = RuntimePolicyV1.model_validate({"version": 1})
    assert await async_subagent_targets(db, conversation, OWNER, plain, [spec]) == ()
    conversation.source = "independent_job"
    assert await async_subagent_targets(db, conversation, OWNER, policy, [spec]) == ()
    conversation.source = "ui"
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    assert await async_subagent_targets(db, conversation, OWNER, policy, [spec]) == ()


@pytest.mark.parametrize("unsupported", ["configured_moderation", "memory_writes"])
async def test_an_unsupported_target_is_not_offered_and_a_stale_offer_cannot_launch(
    db: AsyncSession, parent: Parent, unsupported: str
) -> None:
    conversation = await db.get(Conversation, parent.scope.conversation_id)
    assert conversation is not None
    agent_id = parent.target.agent_id
    child = await db.get(Agent, uuid.UUID(agent_id))
    assert child is not None
    model = await db.get(Model, child.model_id)
    assert model is not None
    if unsupported == "configured_moderation":
        model.provider = "openai"
        child.middleware_configs = [{"type": "openai_moderation", "params": {}}]
    else:
        memory = await db.get(AgentMemorySettings, child.id)
        assert memory is not None
        memory.memory_policy_override = "inherit"
    await db.commit()
    policy = RuntimePolicyV1.model_validate(
        {"version": 1, "async_subagents": {"agents": {agent_id: {}}}}
    )
    spec = {"name": "child", "_moldy_actor_id": agent_id}

    assert await async_subagent_targets(db, conversation, OWNER, policy, [spec]) == ()
    with pytest.raises(TaskRefused):
        await _start(db, parent)
    assert await db.scalar(select(IndependentChatJob.id)) is None
    assert (
        await db.scalar(select(Conversation.id).where(Conversation.source == "independent_job"))
        is None
    )


async def test_stored_middleware_that_never_runs_keeps_a_target_offered(
    db: AsyncSession, parent: Parent
) -> None:
    """A disabled or unknown stored type installs nothing; one that runs still refuses."""
    conversation = await db.get(Conversation, parent.scope.conversation_id)
    assert conversation is not None
    agent_id = parent.target.agent_id
    child = await db.get(Agent, uuid.UUID(agent_id))
    assert child is not None
    never = [{"type": "shell_tool", "params": {}}, {"type": "retired_type", "params": {}}]
    child.middleware_configs = never
    await db.commit()
    policy = RuntimePolicyV1.model_validate(
        {"version": 1, "async_subagents": {"agents": {agent_id: {}}}}
    )
    spec = {"name": "child", "_moldy_actor_id": agent_id}

    offered = await async_subagent_targets(db, conversation, OWNER, policy, [spec])
    assert [target.agent_id for target in offered] == [agent_id]

    child.middleware_configs = [*never, {"type": "tool_retry", "params": {}}]
    await db.commit()
    assert await async_subagent_targets(db, conversation, OWNER, policy, [spec]) == ()


async def test_a_company_allows_background_work_before_its_agents_use_it(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await jobs_allowed(db, OWNER, user_started=False) is True
    for key in (CHAT_WORK_NOTIFICATIONS, AGENTS_ASYNC_SUBAGENTS):
        monkeypatch.setitem(
            cast("dict[str, Setting]", REGISTRY),
            key,
            replace(REGISTRY[key], defaults={"personal": True, "company": False}),
        )

    assert await jobs_allowed(db, OWNER, user_started=False) is False
    with pytest.raises(TaskRefused):
        await _start(db, parent, call="call-9")
    company = Stored(kind="company", company={CHAT_WORK_NOTIFICATIONS: True})
    assert decide(AGENTS_ASYNC_SUBAGENTS, company).reason == "company_off"
    allowed = Stored(
        kind="company",
        company={CHAT_WORK_NOTIFICATIONS: True, AGENTS_ASYNC_SUBAGENTS: True},
    )
    assert decide(AGENTS_ASYNC_SUBAGENTS, allowed).value is True
    assert decide(AGENTS_ASYNC_SUBAGENTS, Stored(kind="personal")).value is True
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", False)
    assert decide(AGENTS_ASYNC_SUBAGENTS, allowed).reason == "operator_stop"


async def test_delivered_result_links_only_the_matching_child_request(
    db: AsyncSession, parent: Parent
) -> None:
    from datetime import UTC, datetime

    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.services.message_origins import message_origins

    job = await _start(db, parent)
    await _end(db, job.child_run_id)
    await results.deliver_job_result(job.id, OWNER)
    _, (steer,) = await _inbox(db, parent.scope.conversation_id)
    conv = await db.get_one(Conversation, parent.scope.conversation_id)
    key = steer_message_id(steer.id)
    assert key not in await message_origins(db, conv, OWNER)
    steer.delivery_started_at = datetime.now(UTC)
    await db.commit()
    linked = (await message_origins(db, conv, OWNER))[key]
    assert linked.conversation_id == job.child_conversation_id
    assert linked.message_id == str(job.request_id)
    steer.sender_run_id = parent.run_id
    await db.commit()
    assert key not in await message_origins(db, conv, OWNER)


@pytest.mark.parametrize(
    ("enabled", "pinned", "owned"),
    [(False, True, True), (True, True, True), (True, False, True), (True, True, False)],
)
async def test_background_agent_uses_distinct_registered_execution_per_delegation(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    pinned: bool,
    owned: bool,
    tmp_path,
) -> None:
    from app.chat_recovery.fence import claim_run_owner, run_fence_scope
    from app.services.execution_contract.admission import request_for_run

    (
        root,
        child,
        conversation,
        model,
        org,
        run,
        parent,
        original,
        parent_fence,
    ) = await messaging_parent(db, monkeypatch, enabled, pinned)
    with run_fence_scope(parent_fence if owned else None):
        first = await _start(db, parent)
        duplicate = await _start(db, parent)
        second = await _start(db, parent, call="call-2")
    assert first.id == duplicate.id != second.id
    participating = enabled and pinned and owned
    seen = set()
    for job in [first, second]:
        req = await request_for_run(db, job.child_run_id)
        if participating:
            assert req and req.origin_request_id == original.request_id
            assert req.conversation_id == job.child_conversation_id
            assert req.source_id == str(job.id)
            assert req.request_id not in seen
            seen.add(req.request_id)
        else:
            assert req is None
    if participating:
        from app.authz.execution_access import Pins
        from app.chat_recovery.fence import RunOwnershipLost
        from app.models.team import Task
        from app.team.independent import join_job, prepared_members
        from app.team.messages import TeamSession, send

        await db.commit()
        await _prepared_sibling(db, monkeypatch, tmp_path, second, model.model_name, parent_fence)
        await db.commit()
        worker = await _run(db, first.child_run_id)
        await transition_run(db, worker, "running", worker_instance_id="job")
        worker.recovery_runtime_digest = "b" * 64
        fence = claim_run_owner(worker, "job")
        await db.commit()
        assert set(await prepared_members(db, OWNER, worker)) == {root.id, child.id}
        group, member = await join_job(db, fence, create=True)
        target = (await db.scalars(select(Task).filter_by(team_id=group.id, mode="root"))).one()
        pins = {member: Pins(OWNER), target.id: Pins(OWNER)}
        child_session = TeamSession(group.id, member, fence, pins)
        parent_session = TeamSession(group.id, target.id, parent_fence, pins)
        await db.commit()
        q = await send(db, child_session, "question", "question", "어디까지?", to=target.id)
        await db.commit()
        answer = await send(db, parent_session, "answer", "reply", "국내", question_id=q.id)
        assert answer.recipient_id == member and q.source_run_id == first.child_run_id
        await db.commit()
        from app.team.history import history
        from app.team.runtime import runtime_session

        runtime = await runtime_session(db, parent_fence)
        assert runtime and member in runtime.pins
        exchanges = await history(db, OWNER, conversation)
        assert [entry["text"] for entry in exchanges["messages"]] == [
            "조사 기준은?",
            "가입 후만 포함",
            "어디까지?",
            "국내",
        ]
        from app.chat_recovery.fence import ExecutionPermissionChanged
        from app.team.access import clock
        from app.team.context import require_current_context

        answer.read_at = await clock(db)
        answer.state = "consumed"
        answer.consuming_run_id = worker.id
        answer.consuming_checkpoint = "worker-confirmed"
        await db.commit()
        await require_current_context(db, fence)
        from app.team.history import Choice, decide
        from app.team.messages import request_user_decision

        another = await send(db, child_session, "clarify", "question", "일정은?", to=target.id)
        await db.commit()
        await request_user_decision(db, parent_session, another.id, "일정 확인")
        await db.commit()
        await decide(
            db,
            OWNER,
            conversation.id,
            group.id,
            another.id,
            Choice(action="stop", version=another.version),
        )
        await db.commit()
        await db.refresh(first)
        await db.refresh(second)
        assert first.cancel_requested_at and second.cancel_requested_at is None
        assert another.decision == "canceled"
        sibling = (await db.scalars(select(Task).filter_by(delegation_id=second.id))).one()
        assert sibling.state == "running"
        runtime = await runtime_session(db, parent_fence)
        assert runtime
        from app.chat_recovery.fence import fence_for_run

        sibling_fence = fence_for_run(await _run(db, second.child_run_id))
        sibling_session = TeamSession(group.id, sibling.id, sibling_fence, runtime.pins)
        pending = await send(db, sibling_session, "last", "question", "추가 자료?", to=target.id)
        await db.commit()
        await _end(db, second.child_run_id)
        await db.refresh(sibling)
        await db.refresh(pending)
        await db.refresh(group)
        assert sibling.state == "completed"
        assert pending.decision == "canceled" and pending.state == "canceled"
        assert not group.closed and group.held_replies == 0
        assert not await prepared_members(db, OWNER, worker)
        with pytest.raises(RunOwnershipLost):
            await send(db, child_session, "late", "report", "늦음", to=target.id)
        org.settings = {**(org.settings or {}), "features": {"agents.team_parent": False}}
        await db.commit()
        with pytest.raises(ExecutionPermissionChanged):
            await require_current_context(db, fence)


async def _prepared_sibling(db, monkeypatch, tmp_path, job, model_name, parent_fence):
    import asyncio
    import json

    from langchain_core.messages import AIMessage, ToolMessage

    from app.agent_runtime.runtime_hydration_guard import post_marker_execution
    from app.chat_recovery.fence import fence_for_run, run_fence_scope
    from app.dependencies import CurrentUser
    from app.models.conversation_run import ConversationRunToolReceipt
    from app.models.team import Message, Task
    from app.services.agent_execution_runtime import RuntimeOwnershipRequest
    from tests.authz import prepared_adapter_testkit as adapter
    from tests.authz import prepared_materialization_testkit as kit
    from tests.authz.execution_gateway_testkit import GatewayGraph
    from tests.test_team_runtime import answer_in_active_graph

    kit.meter_scripted_team(monkeypatch)
    registry = kit.fresh_registry(monkeypatch)
    adapter.patch_keys(monkeypatch)
    seeded = adapter.Seeded(
        GatewayGraph(OWNER, job.child_agent_id, (job.child_conversation_id,)),
        job.child_run_id,
        RuntimeOwnershipRequest(
            job.child_run_id, job.child_conversation_id, job.child_agent_id, OWNER
        ),
        CurrentUser(id=OWNER.user_id, email="owner@task6.test", name="owner", is_super_user=False),
        model_name,
        "",
        "",
        job.child_agent_id,
    )
    question_sent = asyncio.Event()
    answer_sent = asyncio.Event()
    observed = []
    generate = kit.GuardedScriptedModel._agenerate

    @wraps(generate)
    async def step(self, messages, *args, **kwargs):
        observed.append(str(messages[-1].content))
        messages = plain_tool_results(messages)
        result = await generate(self, messages, *args, **kwargs)
        if isinstance(messages[-1], ToolMessage):
            if messages[-1].name == "list_teammates":
                recipient = json.loads(messages[-1].text)[0]["id"]
                result.generations[0].message = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "ask-2",
                            "name": "send_team_message",
                            "args": {"kind": "question", "to": recipient, "text": "조사 기준은?"},
                        }
                    ],
                )
            elif messages[-1].name == "send_team_message":
                assert "question_id" in json.loads(messages[-1].text)
                question_sent.set()
                await asyncio.wait_for(answer_sent.wait(), 30)
                result.generations[0].message = AIMessage(
                    content="",
                    tool_calls=[{"id": "next-step", "name": "list_teammates", "args": {}}],
                )
        return result

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", step)
    prepare = adapter.resolver(seeded, tmp_path)
    lease, _ = await adapter.materialize(
        seeded,
        prepare,
        {
            model_name: [
                AIMessage(
                    content="", tool_calls=[{"id": "list-2", "name": "list_teammates", "args": {}}]
                ),
                AIMessage("ask"),
                AIMessage("continue"),
                AIMessage("ready"),
            ]
        },
    )
    try:
        assert lease.binding.independent_job
        assert any("list_teammates" in i for i in lease.descriptor_ids)
        assert prepare.execution_cfg
        worker = await _run(db, job.child_run_id)
        fence = fence_for_run(worker).with_config(prepare.execution_cfg)
        await db.commit()

        async def work():
            with run_fence_scope(fence), post_marker_execution(str(worker.id)):
                await lease.runnable.ainvoke({"messages": list(lease.messages)}, dict(lease.config))

        async with asyncio.TaskGroup() as group:
            group.create_task(work())
            await asyncio.wait_for(question_sent.wait(), 30)
            q = (await db.scalars(select(Message).filter_by(kind="question"))).one()
            await db.commit()
            await answer_in_active_graph(parent_fence, q.id)
            answer = (await db.scalars(select(Message).filter_by(question_id=q.id))).one()
            await db.commit()
            answer_sent.set()
        assert sum("가입 후만 포함" in text for text in observed) == 1
        await db.refresh(q)
        await db.refresh(answer)
        assert q.state == answer.state == "consumed"
        assert (
            q.model_event_id and answer.model_event_id and q.model_event_id != answer.model_event_id
        )
        from app.models.spend_event import SpendEvent

        charge = await db.get_one(SpendEvent, (OWNER.tenant_id, answer.model_event_id))
        assert (charge.tokens_in, charge.tokens_out, charge.cost_usd) == (3, 2, Decimal("0.05"))
        receipt = (
            await db.scalars(
                select(ConversationRunToolReceipt).filter_by(
                    run_id=worker.id, tool_name="list_teammates", tool_call_id="list-2"
                )
            )
        ).one()
        root = (await db.scalars(select(Task).filter_by(mode="root"))).one()
        assert str(root.id) in receipt.result_json["content"]
    finally:
        await registry.terminalize(seeded.run_id)


async def messaging_parent(db, monkeypatch, enabled=True, pinned=True, *, peer=False):
    from app.models.organization import Organization
    from app.services.execution_contract.admission import request_for_run
    from app.team.settings import TeamPolicy, save_policy

    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {OWNER.tenant_id: [OWNER.org_id]})
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100"))
    root, child, conversation = await _seed_execution_tree(db)
    model = await db.get_one(Model, child.model_id)
    model.context_window, model.max_output_tokens = 1000, 100
    model.cost_per_input_token = model.cost_per_output_token = Decimal("0.01")
    model.provider = "openai_compatible"
    child.runtime_policy = {"version": 1}
    db.add(AgentMemorySettings(agent_id=child.id, memory_policy_override="off"))
    org = await db.get_one(Organization, OWNER.org_id)
    prior_features = (org.settings or {}).get("features", {})
    assert isinstance(prior_features, dict)
    org.settings = {
        **(org.settings or {}),
        "features": {**prior_features, "agents.team_parent": True, "agents.team_peer": peer},
    }
    await db.flush()
    for agent in (root, child):
        await save_policy(
            db, OWNER, agent.id, TeamPolicy(revision=0, team_parent=True, team_peer=peer)
        )
    await db.commit()
    monkeypatch.setattr(settings, "team_messaging_enabled", enabled)
    if not enabled:
        from app.team.settings import read_policy

        policy = await read_policy(db, OWNER, root.id)
        assert policy.team_parent and not policy.effective.team_parent
    run = await _parent_run(db, conversation)
    parent = Parent(
        TaskScope(OWNER, conversation.id, run.id),
        AsyncSubagentTarget(str(child.id), "child", "Compare"),
        run.id,
    )
    from app.chat_recovery.fence import claim_run_owner

    original = await request_for_run(db, run.id)
    assert original
    run.recovery_runtime_digest = "a" * 64 if pinned else None
    parent_fence = claim_run_owner(run, "parent")
    await db.commit()
    return root, child, conversation, model, org, run, parent, original, parent_fence
