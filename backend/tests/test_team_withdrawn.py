"""What an agent may no longer be told of its team is settled once, before a run sends anything."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, update

from app.agent_runtime.conversation_checkpointer import require_conversation_thread
from app.agent_runtime.e2e_scripted_model import plain_tool_results
from app.agent_runtime.runtime_config import AsyncSubagentTarget
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.async_tasks import service
from app.async_tasks.service import TaskRefused, TaskScope
from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, with_designation
from app.authz.execution_access import Decision, Pins, check_access
from app.authz.tool_definitions import DefinitionPin
from app.chat_recovery.fence import (
    ExecutionAuthorityUnavailable,
    ExecutionPermissionChanged,
    claim_run_owner,
    fence_for_run,
    run_fence_scope,
    visible_main_messages,
)
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_reference.lineage import KEY as REFERENCES
from app.conversation_runs.sources import (
    CONVERSATION_MESSAGE,
    CONVERSATION_REPLY,
    SUBAGENT_RESULT,
)
from app.exceptions import AppError
from app.models.agent_subagent import AgentSubAgentLink
from app.models.authz import ResourceGrant
from app.models.connection_profile import ConnectionProfile
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.organization import Organization, Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.team import Split, Task, Team
from app.services.ag_ui_queue_branch import pin_selected_queue_head
from app.services.conversation_goal_interrupts import waiting_goal_input_reason
from app.services.conversation_pending_interrupts import _checkpoint_interrupts
from app.services.conversation_resume_checkpoint_args import _raw_pending_actions_by_interrupt
from app.services.conversation_run_recovery_checkpoint import (
    RecoveryCheckpointBlocked,
    resolve_recovery_checkpoint,
)
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_steer_branch import _pin
from app.services.conversation_run_steer_rollover import _confirmed_deliveries
from app.services.execution_contract.identity import ContractError
from app.services.independent_job_runs import describe_jobs
from app.services.queue_result_access import (
    ResultOrigins,
    hidden_results,
    result_origins,
    unshown_results,
)
from app.team import context, independent
from app.team.access import clock
from app.team.context import can_read_thread
from app.team.independent import join_job
from app.team.live import restore_chat_inputs
from app.team.messages import TeamSession, send
from app.team.settings import TeamPolicy, save_policy
from app.team.withdrawn import Mark, leave_out, left_out, unshown
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.execution_contract.test_access import running
from tests.execution_contract.test_access_many_tools import KINDS, Attached
from tests.test_async_tasks import OWNER, Parent, _parent_run, _run, _start, messaging_parent
from tests.test_async_tasks import background_work_on as background_work_on
from tests.test_async_tasks import parent as parent
from tests.test_team_messages import setup
from tests.test_team_split import call, prepare_team

BRANCH = [
    HumanMessage("조사해 줘", id="q1"),
    AIMessage("", id="a1", tool_calls=[{"id": "task-1", "name": "task", "args": {}}]),
    ToolMessage("찾았습니다.", id="t1", tool_call_id="task-1"),
    AIMessage("정리했습니다.", id="a2"),
    HumanMessage("하나", id="q2"),
    AIMessage("하나 답", id="a3"),
    HumanMessage("둘", id="q3"),
]


@pytest.mark.parametrize(
    ("known", "closed", "unclosed"),
    [
        ([Mark({"x": "a2"})], [], [3]),
        ([Mark({"x": "a2"}, "q2")], [range(3, 4)], []),
        ([Mark({"x": "a2"}, "q2"), Mark({"x": "a2"}, "q3")], [range(3, 4)], []),
        ([Mark({"x": "task-1"}, "q2")], [range(1, 4)], []),
        ([Mark({"x": None}, "q2")], [range(4)], []),
        ([Mark({"x": "elsewhere"}, "q2")], [], []),
        ([Mark({"x": "a3"}, "q2"), Mark({"x": "a3"}, "q3")], [range(5, 6)], []),
        ([Mark({"x": "a2"}, "elsewhere"), Mark({"x": "a2"})], [], [3]),
        ([Mark({"x": "a2"}, "q2"), Mark({"x": "a2", "y": "a3"})], [range(3, 4)], [5]),
    ],
)
def test_a_stretch_starts_where_it_was_read_and_ends_with_the_question_of_the_run_that_left_it_out(
    known: list[Mark], closed: list[range], unclosed: list[int]
) -> None:
    assert left_out(BRANCH, known) == (closed, unclosed)


@pytest.mark.parametrize("named", [True, False])
async def test_a_job_goes_on_whether_or_not_the_keys_of_its_skills_were_kept(
    db, monkeypatch, named: bool
) -> None:
    *_, parent, _, parent_fence = await messaging_parent(db, monkeypatch)
    with run_fence_scope(parent_fence):
        job = await _start(db, parent)
    worker = await _run(db, job.child_run_id)
    await transition_run(db, worker, "running", worker_instance_id="job")
    worker.recovery_runtime_digest = "b" * 64
    since = DefinitionPin("skill", uuid4(), "the same version", False, (uuid4(),))
    first = replace(
        claim_run_owner(worker, "job"),
        credentials=(since if named else replace(since, keys=None),),
    )
    await db.commit()
    with monkeypatch.context() as admitted:
        admitted.setattr(independent, "check_access", AsyncMock(return_value=Decision("allow")))
        joined = await join_job(db, first, create=True)
    await db.commit()
    assert await join_job(db, replace(first, credentials=(since,)), create=False) == joined
    changed = replace(since, version="another version")
    with pytest.raises(ContractError):
        await join_job(db, replace(first, credentials=(changed,)), create=False)


async def _turn_off(db) -> None:
    org = await db.get_one(Organization, OWNER.org_id, populate_existing=True)
    org.settings = {**org.settings, "features": {"agents.team_parent": False}}
    await db.commit()


async def _answered_job(db, monkeypatch):
    """A background job that read what the agent answered it."""
    *_, run, parent, _, parent_fence = await messaging_parent(db, monkeypatch)
    with run_fence_scope(parent_fence):
        job = await _start(db, parent)
    worker = await _run(db, job.child_run_id)
    await transition_run(db, worker, "running", worker_instance_id="job")
    worker.recovery_runtime_digest = "b" * 64
    fence = claim_run_owner(worker, "job")
    await db.commit()
    team, member = await join_job(db, fence, create=True)
    root = (await db.scalars(select(Task).filter_by(team_id=team.id, mode="root"))).one()
    pins = {member: Pins(OWNER), root.id: Pins(OWNER)}
    await db.commit()
    asked = await send(
        db,
        TeamSession(team.id, member, fence, pins),
        "question",
        "question",
        "어디까지?",
        to=root.id,
    )
    await db.commit()
    answer = await send(
        db,
        TeamSession(team.id, root.id, parent_fence, pins),
        "answer",
        "reply",
        "국내",
        question_id=asked.id,
    )
    answer.read_at = await clock(db)
    answer.state = "consumed"
    answer.consuming_run_id = worker.id
    answer.consuming_checkpoint = "worker-confirmed"
    await db.commit()
    return run, parent_fence, job, answer


async def _reports(db, run, answer):
    """The background job then writes to the agent, which reads it."""
    team = await db.get_one(Team, answer.team_id)
    root = (await db.scalars(select(Task).filter_by(team_id=team.id, mode="root"))).one()
    member = answer.recipient_id
    fence = fence_for_run(await _run(db, answer.consuming_run_id))
    session = TeamSession(team.id, member, fence, {member: Pins(OWNER), root.id: Pins(OWNER)})
    report = await send(db, session, "report", "report", "중간 보고", to=root.id)
    report.read_at, report.state = await clock(db), "consumed"
    report.consuming_run_id, report.consuming_checkpoint = run.id, "root-confirmed"
    report.model_output_id = "read-the-report"
    await db.commit()
    return report


async def test_a_report_stays_when_a_question_comes_while_its_sender_reads_an_answer(
    db, monkeypatch
) -> None:
    run, fence, _, answer = await _answered_job(db, monkeypatch)
    report = await _reports(db, run, answer)
    read = answer.read_at, answer.consuming_checkpoint
    answer.state, answer.read_at, answer.consuming_checkpoint = "inflight", None, None
    await db.commit()
    with pytest.raises(ExecutionAuthorityUnavailable):
        await leave_out(fence, run, again=False)
    with pytest.raises(GateRejected) as unknown:
        await unshown(db, OWNER, run.conversation_id, [answer.team_id])
    assert unknown.value.status == 503
    answer.state, (answer.read_at, answer.consuming_checkpoint) = "consumed", read
    await db.commit()
    assert await leave_out(fence, run, again=False) == fence
    assert "team_withdrawn_v1" not in ((await _run(db, run.id)).metadata_json or {})
    assert await unshown(db, OWNER, run.conversation_id, [answer.team_id]) == {}

    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    assert report.id in (await leave_out(fence, run, again=False)).withdrawn


async def test_the_result_of_a_background_job_that_read_it_is_left_out(db, monkeypatch) -> None:
    run, fence, job, answer = await _answered_job(db, monkeypatch)
    result: ResultOrigins = {uuid4(): (job.id, job.child_conversation_id)}
    assert await leave_out(fence, run, again=False) == fence
    with run_fence_scope(fence):
        assert not await hidden_results(db, OWNER, result)
    await _turn_off(db)

    settled = await leave_out(fence, run, again=False)
    run = await _run(db, run.id)
    items = (run.metadata_json or {})["team_withdrawn_v1"]["items"]
    assert items[str(answer.id)] == job.tool_call_id
    assert answer.id in settled.withdrawn and fence_for_run(run).withdrawn == settled.withdrawn
    with run_fence_scope(settled):
        assert await hidden_results(db, OWNER, result) == set(result)


async def test_only_what_was_handed_on_after_it_was_read_is_left_out(db, monkeypatch) -> None:
    run, fence, read_by, answer = await _answered_job(db, monkeypatch)
    scope = TaskScope(OWNER, run.conversation_id, run.id)
    parent = Parent(
        scope, AsyncSubagentTarget(str(read_by.child_agent_id), "child", "비교"), run.id
    )
    with run_fence_scope(fence):
        before, after = [await _start(db, parent, f"launch-{n}") for n in (2, 3)]
    answer.created_at = before.created_at + timedelta(minutes=1)
    after.created_at = before.created_at + timedelta(minutes=2)
    other = uuid4()
    asked = ConversationRunInput(
        conversation_id=run.conversation_id,
        user_id=run.user_id,
        client_request_id="asked",
        source=CONVERSATION_MESSAGE,
        status="pending",
        position=1,
        input_payload={},
        sender_run_id=run.id,
    )
    db.add(asked)
    await db.commit()
    replied = ConversationRunInput(
        id=uuid4(), source=CONVERSATION_REPLY, sender_conversation_id=run.conversation_id
    )
    unasked = ConversationRunInput(
        id=uuid4(), source=CONVERSATION_REPLY, sender_conversation_id=other
    )
    origins: ResultOrigins = {
        job.id: (job.id, job.child_conversation_id) for job in (before, after)
    }
    origins |= result_origins([replied, unasked])
    with run_fence_scope(fence):
        assert not await hidden_results(db, OWNER, origins)
    await _turn_off(db)

    settled = await leave_out(fence, run, again=False)
    with run_fence_scope(settled):
        assert await hidden_results(db, OWNER, origins) == {after.id, replied.id}
        assert [view.job.id for view in await service.list_tasks(db, scope)] == [before.id]
        with pytest.raises(TaskRefused):
            await service.get_task(db, scope, after.id)
    await service.update_task(db, scope, before.id, "이것도 봐", "call-9")
    await db.commit()
    with run_fence_scope(settled):
        assert before.id in await hidden_results(db, OWNER, origins)
    assert {view.job.id for view in await service.list_tasks(db, scope)} >= {before.id, after.id}


async def test_work_that_was_started_after_a_look_into_a_deleted_chat_is_left_out(
    db, parent, monkeypatch
) -> None:
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    run = await _run(db, parent.run_id)
    job = await _start(db, parent)
    result: ResultOrigins = {uuid4(): (job.id, job.child_conversation_id)}
    fence = claim_run_owner(run, "parent")
    await db.commit()
    assert await leave_out(fence, run, again=False) == fence
    assert [view.task_title for view in await describe_jobs(db, [job], OWNER, screen=True)][0]
    run.metadata_json = {**(run.metadata_json or {}), REFERENCES: {f"chat/{uuid4()}": "seen"}}
    await db.commit()
    (view,) = await describe_jobs(db, [job], OWNER, screen=True)
    assert view.task_title is None
    chat = run.conversation_id
    assert await unshown_results(db, OWNER, chat, result) == set(result)
    await db.refresh(run)

    settled = await leave_out(fence, run, again=False)
    assert settled.withdrawn == {run.id}
    with run_fence_scope(settled):
        assert await hidden_results(db, OWNER, result) == set(result)


async def test_a_run_that_starts_with_such_a_result_does_not_answer_it(db, monkeypatch) -> None:
    run, fence, job, _ = await _answered_job(db, monkeypatch)
    db.add(
        ConversationRunInput(
            conversation_id=run.conversation_id,
            user_id=run.user_id,
            run_id=run.id,
            client_request_id="result",
            source=SUBAGENT_RESULT,
            status="claimed",
            position=1,
            input_payload={},
            sender_task_id=job.id,
        )
    )
    await db.commit()
    await _turn_off(db)
    with pytest.raises(ExecutionPermissionChanged):
        await leave_out(fence, run, again=False)


async def test_a_report_that_rests_on_what_may_not_be_read_is_left_out_with_it(
    db, monkeypatch
) -> None:
    """One helper told the other, which reported. Another report rests on nothing."""
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    root, a, b = await setup(db)
    ctx, fence = root.fence.tenant, root.fence
    sent = []
    for key, sender, to in (("raw", a, b), ("summary", b, root), ("own", a, root)):
        row = await send(db, sender, key, "report", key, to=to.task_id)
        row.read_at, row.state = await clock(db), "consumed"
        row.consuming_run_id, row.consuming_checkpoint = fence.run_id, key
        row.model_output_id = key
        await db.commit()
        sent.append(row.id)
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {"features": {"agents.team_parent": True, "agents.team_peer": False}}
    await db.commit()
    assert not await can_read_thread(db, ctx, fence.conversation_id)

    settled = await leave_out(fence, await _run(db, fence.run_id), again=False)
    assert settled.withdrawn == set(sent[:2])
    assert await can_read_thread(db, ctx, fence.conversation_id, without=settled.withdrawn)


async def test_an_answer_that_read_it_is_not_sent_again(db, monkeypatch) -> None:
    run, fence, _, answer = await _answered_job(db, monkeypatch)
    answer.model_output_id = "read-it"
    await db.commit()
    await _turn_off(db)
    settled = await leave_out(fence, run, again=False)
    with pytest.raises(ExecutionPermissionChanged):
        await restore_chat_inputs(settled, {"read-it": []})


async def test_the_main_chat_goes_on_after_a_helper_with_results_in_it_was_disconnected(
    db, monkeypatch
) -> None:
    """There the results that may not be read any more leave with the runs that brought them."""
    run, fence, job, answer = await _answered_job(db, monkeypatch)
    db.add(
        ConversationRunInput(
            conversation_id=run.conversation_id,
            user_id=run.user_id,
            run_id=run.id,
            client_request_id="result",
            source=SUBAGENT_RESULT,
            status="claimed",
            position=1,
            input_payload={},
            sender_task_id=job.id,
            sender_conversation_id=job.child_conversation_id,
        )
    )
    await transition_run(db, run, "completed")
    conversation = await db.get_one(Conversation, run.conversation_id)
    asked = await _parent_run(db, conversation)
    fence = claim_run_owner(asked, "parent")
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    config: RunnableConfig = {
        "configurable": {"thread_id": str(conversation.id), "checkpoint_ns": ""}
    }
    said = [HumanMessage("결과가 왔습니다.", id="q1"), AIMessage("국내입니다.", id="a1")]
    for one, messages in ((run, said), (asked, [*said, HumanMessage("다음", id="q2")])):
        saved = empty_checkpoint()
        saved["channel_values"] = {"messages": messages}
        saved["channel_versions"] = {"messages": len(messages)}
        source: Any = {"moldy_run_id": str(one.id), "moldy_tenant_id": str(OWNER.tenant_id)}
        config = await saver.aput(config, saved, source, {"messages": len(messages)})
    await db.execute(update(AgentSubAgentLink).values(link_status="broken"))
    await db.commit()

    settled = await leave_out(fence, asked, again=False)
    assert answer.id in settled.withdrawn
    assert await visible_main_messages(settled) == {"q2"}


async def _pins_the_queue(db, conversation, run) -> None:
    queued = ConversationRunInput(source="chat", checkpoint_id=None)
    assert await pin_selected_queue_head(db, conversation, queued, OWNER)
    assert queued.checkpoint_id == conversation.active_branch_checkpoint_id


async def _pins_what_a_steer_left(db, conversation, run) -> None:
    queued, head = ConversationRunInput(source="steer"), conversation.active_branch_checkpoint_id
    steer: Any = SimpleNamespace(run_id=run.id, source_branch_checkpoint_id=head)
    assert await _pin(db, conversation, queued, steer, OWNER)
    assert queued.checkpoint_id == head


async def _looks_where_a_lost_run_stopped(db, conversation, run) -> None:
    cfg: Any = SimpleNamespace(
        thread_id=str(conversation.id),
        org_context=OWNER,
        agent_id=str(run.agent_id),
        runtime_profile="standard",
    )
    with pytest.raises(RecoveryCheckpointBlocked):
        await resolve_recovery_checkpoint(db, run, cfg)


async def _names_what_the_goal_waits_for(db, conversation, run) -> None:
    run.status, run.interrupt_id = "interrupted", "ask"
    await db.commit()
    reason = await waiting_goal_input_reason(db, conversation_id=conversation.id, context=OWNER)
    assert reason == "approval_pending"


async def _knows_the_delivered_steers(db, conversation, run) -> None:
    steer: Any = SimpleNamespace(id=uuid4(), delivery_started_at=await clock(db))
    assert await _confirmed_deliveries(db, OWNER, run, [steer]) == frozenset()


async def _finds_the_waiting_approvals(db, conversation, run) -> None:
    assert await _checkpoint_interrupts(conversation, db, OWNER) == []
    actions = await _raw_pending_actions_by_interrupt(conversation, [], db=db, context=OWNER)
    assert actions == {}


@pytest.mark.parametrize(
    "goes_on",
    [
        _pins_the_queue,
        _pins_what_a_steer_left,
        _looks_where_a_lost_run_stopped,
        _names_what_the_goal_waits_for,
        _knows_the_delivered_steers,
        _finds_the_waiting_approvals,
    ],
)
async def test_a_chat_that_may_not_be_shown_is_still_taken_further(
    db, monkeypatch, goes_on
) -> None:
    run, *_ = await _answered_job(db, monkeypatch)
    conversation = await db.get_one(Conversation, run.conversation_id)
    saved = empty_checkpoint()
    saved["channel_values"] = {"messages": [HumanMessage("조사해 줘", id="q1")]}
    saved["channel_versions"] = {"messages": 1}
    source: Any = {"moldy_run_id": str(run.id), "moldy_tenant_id": str(OWNER.tenant_id)}
    thread = str(conversation.id)
    saver = InMemorySaver()
    await saver.aput(
        {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}, saved, source, {"messages": 1}
    )
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    conversation.active_branch_checkpoint_id = saved["id"]
    await db.commit()
    await _turn_off(db)

    with pytest.raises(AppError):
        await require_conversation_thread(db, thread, OWNER)
    someone_else = replace(OWNER, user_id=uuid4())
    with pytest.raises(AppError):
        await require_conversation_thread(db, thread, someone_else, goes_on=True)
    await goes_on(db, conversation, run)


async def test_nothing_is_left_out_while_the_right_cannot_be_checked(db, monkeypatch) -> None:
    run, fence, _, _ = await _answered_job(db, monkeypatch)
    await _turn_off(db)

    async def unknown(*_: object, **__: object) -> None:
        raise ContractError("authority_unavailable", retryable=True)

    with monkeypatch.context() as outage:
        outage.setattr(context, "resolve", unknown)
        with pytest.raises(ExecutionAuthorityUnavailable):
            await leave_out(fence, run, again=False)
    assert "team_withdrawn_v1" not in ((await _run(db, run.id)).metadata_json or {})


@pytest.mark.parametrize("dynamic", [False, True], ids=["registered", "temporary"])
async def test_the_result_of_a_team_task_is_left_out_from_the_call_that_brought_it(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic
) -> None:
    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    role = "temporary-researcher" if dynamic else seed.child_name
    generate = kit.GuardedScriptedModel._generate

    def step(self, messages, *args, **kwargs):
        last = plain_tool_results(messages)[-1]
        if dynamic and str(last.content) == "시장 조사":
            answer = AIMessage("조사 결과", id="member-answer")
            return ChatResult(generations=[ChatGeneration(message=answer)])
        out = generate(self, messages, *args, **kwargs)
        if isinstance(last, ToolMessage) and last.tool_call_id == "launch":
            task = json.loads(str(last.content))["task_id"]
            out.generations[0].message = call("wait_team_task", "collect", task_id=task)
        return out

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    launch = call("start_team_task", "launch", subagent_type=role, description="시장 조사")
    scripts = {
        seed.root_model: [launch, AIMessage("accepted"), AIMessage("done")],
        seed.child_model: [AIMessage("조사 결과", id="member-answer")],
    }
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        assert prepare.execution_cfg
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
        owner, returned = seed.graph.context, (await db.scalars(select(Split))).one()
        await db.commit()
        agent = seed.graph.agent_id if dynamic else seed.child_agent_id
        off = TeamPolicy(revision=1, team_parent=False, team_peer=True)
        await save_policy(db, owner, agent, off)
        await db.commit()
        assert not await can_read_thread(db, owner, fence.conversation_id)
        await db.commit()

        settled = await leave_out(fence, run, again=False)
        assert settled.withdrawn == {returned.id}
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        assert run.metadata_json["team_withdrawn_v1"]["items"] == {str(returned.id): "collect"}
        without = settled.withdrawn
        assert await can_read_thread(db, owner, fence.conversation_id, without=without)
    finally:
        await registry.terminalize(seed.run_id)


async def _company(db, tools: list[Attached], *, reaches: bool) -> None:
    key = await db.get_one(Credential, tools[0].pin.credential_id)
    key.scope, key.is_system, key.org_id, key.user_id = "tenant", True, None, None
    company = await db.get_one(Tenant, OWNER.tenant_id)
    orgs = (OWNER.org_id,) if reaches else ()
    company.settings = with_designation(company.settings, CREDENTIAL_ORGS_KEY, key.id, orgs)


async def _blocked(db, tools: list[Attached]) -> None:
    db.add(
        ResourceGrant(
            org_id=OWNER.org_id,
            tenant_id=OWNER.tenant_id,
            resource_type="mcp_tool",
            resource_id=tools[0].tool.id,
            relation="blocked",
            principal_type="user",
            principal_id=OWNER.user_id,
        )
    )


async def _another_account(db, tools: list[Attached]) -> None:
    """It is used from now on, and the first one stays connected."""
    used = tools[0].binding
    assert used
    mine = {"user_id": OWNER.user_id, "org_id": OWNER.org_id, "tenant_id": OWNER.tenant_id}
    other = Credential(
        **mine, id=uuid4(), definition_key="t", name="다른 계정", data_encrypted="x", key_id="k"
    )
    profile = ConnectionProfile(
        **mine, id=uuid4(), definition_key="t", label="처음 계정", credential_id=used.credential_id
    )
    db.add_all([other, profile])
    await db.flush()
    used.profile_id, used.is_default = profile.id, False
    await db.flush()
    same = {"resource_type": used.resource_type, "resource_id": used.resource_id}
    db.add(ResourceCredentialBinding(**mine, **same, credential_id=other.id))


async def _gone(db, tools: list[Attached]) -> None:
    await db.delete(tools[0].binding)


def _at(where: str, **values: Any) -> Callable[[Any, list[Attached]], Awaitable[None]]:
    async def change(_: Any, tools: list[Attached]) -> None:
        for name, value in values.items():
            setattr(getattr(tools[0], where), name, value)

    return change


@pytest.mark.parametrize(
    ("kind", "change", "stays"),
    [
        ("tool", _at("tool", description="다른 일을 합니다"), True),
        ("tool", _at("tool", registration_state="pending"), True),
        ("tool", _another_account, True),
        ("tool", _gone, False),
        ("tool", _at("tool", enabled=False), False),
        ("tool", _at("tool", registration_state="rejected"), False),
        ("tool", _at("link", link_status="broken"), False),
        ("mcp", _at("tool", approved_fingerprint="f" * 64, review_state="pending"), True),
        ("mcp", _at("server", url="https://other.example.test"), True),
        ("mcp", partial(_company, reaches=True), True),
        ("mcp", partial(_company, reaches=False), False),
        ("mcp", _at("server", credential_id=None), False),
        ("mcp", _at("server", registration_state="rejected"), False),
        ("mcp", _at("tool", enabled=False), False),
        ("mcp", _at("link", link_status="broken"), False),
        ("mcp", _blocked, False),
    ],
)
async def test_what_was_written_with_a_tool_stays_until_the_right_to_it_is_taken(
    db, kind: str, change: Callable[[Any, list[Attached]], Awaitable[None]], stays: bool
) -> None:
    _, actor = await running(db)
    assert actor.actor_agent_id
    tools = await KINDS[kind](db, OWNER, actor.actor_agent_id, 2)
    pins, participant = Pins(OWNER, tuple(tool.pin for tool in tools)), actor.participant_id
    await db.commit()
    assert (await check_access(db, participant, "publish", pins, again=True)).allowed
    await db.commit()
    await change(db, tools)
    await db.commit()
    now = await check_access(db, participant, "publish", pins, again=True)
    assert now.code == ("allow" if stays else "denied")
    await db.commit()
    assert not (await check_access(db, participant, "publish", pins)).allowed


@pytest.mark.parametrize("reaches", [True, False])
@pytest.mark.parametrize("status", ["active", "auth_needed", "expired", "disabled"])
async def test_a_company_key_that_asks_to_sign_in_again_is_still_the_company_s(
    db, reaches: bool, status: str
) -> None:
    _, actor = await running(db)
    assert actor.actor_agent_id
    tools = await KINDS["mcp"](db, OWNER, actor.actor_agent_id, 1)
    await _company(db, tools, reaches=reaches)
    key = await db.get_one(Credential, tools[0].pin.credential_id)
    key.status = status
    await db.flush()
    pin = replace(tools[0].pin, revision=key.connection_revision)
    pins, reader = Pins(OWNER, (pin,)), actor.participant_id
    await db.commit()
    now = await check_access(db, reader, "publish", pins, again=True)
    assert now.allowed == (reaches and status != "disabled")
    await db.commit()
    strict = await check_access(db, reader, "publish", pins)
    assert strict.allowed == (reaches and status == "active")
