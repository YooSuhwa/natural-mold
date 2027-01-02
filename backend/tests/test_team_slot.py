from decimal import Decimal
from functools import wraps

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select

from app.agent_runtime.e2e_scripted_model import plain_tool_results
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.async_tasks import service, slots
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.config import settings
from app.dependencies import CurrentUser
from app.feature_settings import ASYNC_MAX_CONCURRENT
from app.models.execution_contract import Continuation
from app.models.team import Message, Task
from app.services.agent_execution_runtime import RuntimeOwnershipRequest
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.authz.execution_gateway_testkit import GatewayGraph
from tests.test_async_task_turns import _limit, _working
from tests.test_async_tasks import OWNER, _run, _start, messaging_parent
from tests.test_async_tasks import background_work_on as background_work_on


def seed(job, run_id, name):
    return adapter.Seeded(
        GatewayGraph(OWNER, job.child_agent_id, (job.child_conversation_id,)),
        run_id,
        RuntimeOwnershipRequest(run_id, job.child_conversation_id, job.child_agent_id, OWNER),
        CurrentUser(id=OWNER.user_id, email="owner@task6.test", name="owner", is_super_user=False),
        name,
        "",
        "",
        job.child_agent_id,
    )


def call(name, **args):
    return AIMessage(content="", tool_calls=[{"id": name, "name": name, "args": args}])


@pytest.mark.parametrize(
    "scenario",
    [
        "early",
        "repriced",
        "streak",
        "quota",
        "connection",
        "approval",
        "revoked",
        "late",
        "expired_reply",
        "expire",
        "cancel",
        "stop",
        "decision",
        "parent_decision",
        "parent_stop",
        "cancel_queued",
        "rollback",
        "peer",
        "peer_cancel",
        "peer_parent_done",
        "parent_done",
        "idle",
        "idle_rollback",
        "idle_failed",
        "idle_metadata_unavailable",
        "direct",
        "paused",
    ],
)
async def test_one_worker_parks_before_sibling_and_resumes_once(
    db, monkeypatch, tmp_path, scenario
):
    await exercise_slot(db, monkeypatch, tmp_path, scenario)


@pytest.mark.usefixtures("new_company")
@pytest.mark.parametrize("scenario", ["approval", "peer", "direct"])
async def test_a_new_companys_worker_parks_and_resumes_once(db, monkeypatch, tmp_path, scenario):
    await exercise_slot(db, monkeypatch, tmp_path, scenario)


async def exercise_slot(
    db, monkeypatch, tmp_path, scenario, *, sessions=None, saver=None, crash=None
):
    idle = scenario.startswith("idle")
    paused = scenario in ("paused", "peer_paused")
    peer = scenario in ("peer", "peer_cancel", "peer_paused", "peer_parent_done")
    import json

    from langchain_core.messages import ToolMessage

    _limit(monkeypatch, ASYNC_MAX_CONCURRENT, 1)
    _, _, conv, model, _, parent_run, parent, _, owner = await messaging_parent(
        db, monkeypatch, peer=peer
    )
    if idle:
        from app.chat_recovery.identity import pin_recovery_digest

        cfg = parent_config(parent_run, parent)
        assert pin_recovery_digest(parent_run, cfg)
    await db.commit()
    with run_fence_scope(owner):
        first = await _start(db, parent)
        second = await _start(db, parent, call="second")
    assert await _working(db, parent) == {first.child_run_id}
    await db.commit()
    if idle or scenario == "peer_parent_done":
        from tests.test_async_tasks import _end

        await _end(db, parent.run_id)
    if scenario == "quota":
        from app.models.organization import Tenant
        from app.tenancy.limit_capacity import active_run_count, reset_rate_windows

        tenant = await db.get_one(Tenant, OWNER.tenant_id)
        ceiling = await active_run_count(db, OWNER.tenant_id)
        tenant.limits = {"concurrent_run_limit": ceiling, "request_rate_limit": 1}
        monkeypatch.setattr(settings, "rate_limit_enabled", False)
        await db.commit()
    if scenario == "idle_rollback":
        from app.services.execution_contract.identity import ContractError
        from app.team import activation as activation_module

        original_reserve = activation_module.reserve_input

        async def no_budget(*args, **kwargs):
            raise ContractError("budget_exceeded")

        monkeypatch.setattr(activation_module, "reserve_input", no_budget)
    kit.meter_scripted_team(monkeypatch, 4, 1)
    registry = kit.fresh_registry(monkeypatch)
    if saver is not None:
        monkeypatch.setattr(kit.checkpointer, "get_checkpointer", lambda: saver)
    adapter.patch_keys(monkeypatch)
    name = model.model_name
    initial = seed(first, first.child_run_id, name)
    prepare = adapter.resolver(initial, tmp_path)
    generate = kit.GuardedScriptedModel._agenerate
    seen = []

    @wraps(generate)
    async def step(self, messages, *args, **kwargs):
        messages = plain_tool_results(messages)
        seen.append(str(messages[-1].content))
        result = await generate(self, messages, *args, **kwargs)
        last = messages[-1]
        if isinstance(last, ToolMessage) and last.name == "list_teammates":
            targets = json.loads(str(last.content))
            if peer:
                assert len(targets) == 2
            to = targets[1 if peer else 0]["id"]
            result.generations[0].message = call(
                "send_team_message", to=to, kind="question", text="조사 기준은?", required=True
            )
        if isinstance(last, ToolMessage) and last.name == "send_team_message":
            qid = json.loads(str(last.content))["question_id"]
            if scenario == "early":
                import asyncio
                from contextvars import Context
                from uuid import UUID

                from tests.test_team_runtime import answer_in_active_graph

                await asyncio.create_task(
                    answer_in_active_graph(owner, UUID(qid)), context=Context()
                )
            result.generations[0].message = call("wait_for_reply", question_id=qid)
        return result

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", step)
    lease, _ = await adapter.materialize(
        initial,
        prepare,
        {
            name: [
                call("list_teammates"),
                AIMessage("ask"),
                AIMessage("wait"),
                AIMessage("unexpected"),
            ]
        },
    )
    try:
        assert prepare.execution_cfg
        worker = await _run(db, first.child_run_id)
        fence = fence_for_run(worker).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(worker.id)):
            from app.agent_runtime.streaming import stream_agent_response
            from app.services.conversation_run_interrupts import (
                has_interrupt_events,
                interrupt_id_from_events,
            )

            if scenario in ("direct", "paused"):
                trace = []
                errors = []
                async for _ in stream_agent_response(
                    lease.runnable,
                    {"messages": list(lease.messages)},
                    dict(lease.config),
                    trace_sink=trace,
                    error_sink=errors,
                    run_id=str(worker.id),
                ):
                    pass
                assert not errors
                graph = await lease.runnable.aget_state(dict(lease.config))
                interrupts = [i for t in graph.tasks for i in t.interrupts]
                assert not has_interrupt_events(trace)
                status = "completed"
                interrupt_id = interrupt_id_from_events(trace)
            else:
                result = await lease.runnable.ainvoke(
                    {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
                )
                if scenario == "early":
                    from app.models.conversation_run import ConversationRun
                    from app.models.team import Delivery

                    assert not result.get("__interrupt__")
                    assert len(seen) == 4 and "가입 후만 포함" in seen[-1]
                    answer = (await db.scalars(select(Message).filter_by(kind="reply"))).one()
                    assert answer.read_at and answer.consuming_run_id == worker.id
                    assert not await db.scalar(select(Continuation.continuation_id))
                    assert not await db.scalar(
                        select(ConversationRun.id).filter_by(parent_run_id=worker.id)
                    )
                    assert set(
                        await db.scalars(select(Delivery.run_id).filter_by(state="consumed"))
                    ) == {parent.run_id, worker.id}
                    from app.team.parking import unfinished

                    assert not await unfinished(db, worker)
                    return
                interrupts = result["__interrupt__"]
                status = "interrupted"
                interrupt_id = interrupts[0].id
        assert len(seen) == 3 and len(interrupts) == 1
        saved = interrupts[0]
        q = (await db.scalars(select(Message).filter_by(source_run_id=worker.id))).one()
        assert saved.value == {"type": "team_reply_wait", "question_id": str(q.id)}
        await db.commit()
        from app.agent_runtime.run_metrics import RunMetricsAccumulator
        from app.services.conversation_run_transitions import _transition

        with run_fence_scope(fence):
            _, outcome = await _transition(
                worker.id,
                status,
                interrupt_id=interrupt_id,
                tenant=OWNER,
                run_metrics=RunMetricsAccumulator(started_at=None),
                model_name=name,
            )
        assert outcome == "interrupted"
        await db.refresh(first)
        await db.refresh(worker)
    finally:
        await registry.terminalize(first.child_run_id)
    await slots.release_after_run(first.child_run_id, OWNER)
    expected = {second.child_run_id}
    if idle and scenario != "idle_rollback":
        from app.models.conversation_run import ConversationRun

        turn = (
            await db.scalars(
                select(ConversationRun.id).filter_by(conversation_id=conv.id, status="queued")
            )
        ).one()
        assert turn != second.child_run_id
        expected.add(turn)
    assert await _working(db, parent) == expected
    assert first.pending_approval_run_id is None
    assert (
        await db.scalars(select(Continuation.wait_kind).filter_by(target_run_id=worker.id))
    ).all() == ["team_reply"]
    assert (await service.get_task(db, parent.scope, first.id)).out.status == "waiting_for_reply"
    task = (await db.scalars(select(Task).filter_by(delegation_id=first.id))).one()
    assert task.interrupt == saved.id and task.waiting_for == q.id
    from app.team.parking import unfinished

    assert await unfinished(db, worker)
    from tests.test_team_runtime import answer_in_active_graph

    await db.commit()
    from fastapi import HTTPException

    from app.models.conversation import Conversation
    from app.models.conversation_run import ConversationRun
    from tests.test_async_task_turns import _resume

    with pytest.raises(HTTPException) as refused:
        await _resume(db, first, worker.id)
    assert refused.value.status_code == 409
    await db.commit()
    child = await db.get_one(Conversation, first.child_conversation_id)
    from app.services.ag_ui_read_pending import read_proven_interrupts
    from app.services.conversation_pending_interrupts import load_pending_interrupt_tasks

    assert not (await read_proven_interrupts(db, child, OWNER, worker)).interrupts
    assert not await load_pending_interrupt_tasks(db, child, user_id=OWNER.user_id, context=OWNER)
    await db.commit()
    from app.models.execution_contract import Reservation
    from app.models.team import Delivery, Team
    from app.services.execution_contract.admission import request_for_run
    from app.services.independent_job_runs import open_agent_task_count
    from app.team.access import clock
    from app.team.lifecycle import settle
    from app.team.wakeup import queue_reply

    team = await db.get_one(Team, task.team_id)
    assert await open_agent_task_count(db, conv.id, OWNER) == 2
    if scenario == "peer_cancel":
        from app.services.independent_job_cancellation import request_job_cancellation

        assert await request_job_cancellation(db, second, OWNER) == second.child_run_id
        await db.commit()
        await db.refresh(task)
        await db.refresh(q)
        assert task.state == q.decision == "canceled"
        assert not task.waiting_for and not task.interrupt
        assert not await db.scalar(select(Delivery.id))
        assert not await db.scalar(select(ConversationRun.id).filter_by(parent_run_id=worker.id))
        from tests.test_async_task_turns import _finish

        assert (await _run(db, second.child_run_id)).status == "canceling"
        assert await open_agent_task_count(db, conv.id, OWNER) == 1
        await _finish(db, second.child_run_id, "canceled")
        assert not await _working(db, parent)
        assert not await open_agent_task_count(db, conv.id, OWNER)
        return
    if scenario in ("expire", "cancel"):
        if scenario == "expire":
            q.expires_at = await clock(db)
            await db.flush()
            await settle(db, team)
        else:
            from app.services.independent_job_cancellation import request_job_cancellation

            assert await request_job_cancellation(db, first, OWNER) is None
        await db.commit()
        assert (await service.get_task(db, parent.scope, first.id)).out.status == (
            "failed" if scenario == "expire" else "canceled"
        )
        assert (await db.scalars(select(Continuation))).one().consumed_at
        request = await request_for_run(db, worker.id)
        assert request and request.state == ("expired" if scenario == "expire" else "canceled")
        assert await _working(db, parent) == {second.child_run_id}
        assert not await db.scalar(select(Delivery.id))
        assert await open_agent_task_count(db, conv.id, OWNER) == 1
        if scenario == "expire":
            from app.async_tasks.results import deliver_result
            from tests.test_async_tasks import _inbox

            await deliver_result(db, first, OWNER)
            await db.commit()
            await deliver_result(db, first, OWNER)
            await db.commit()
            inputs, steers = await _inbox(db, conv.id)
            assert len(inputs) + len(steers) == 1
        return
    if scenario == "quota":
        from datetime import UTC, datetime

        from tests.test_async_tasks import _parent_run

        other_conv = Conversation(
            tenant_id=OWNER.tenant_id,
            org_id=OWNER.org_id,
            user_id=OWNER.user_id,
            agent_id=conv.agent_id,
            agent_name_snapshot="root",
            title="다른 대화",
            last_activity_at=datetime.now(UTC),
        )
        db.add(other_conv)
        await db.commit()
        competing = await _parent_run(db, other_conv)
        assert await active_run_count(db, OWNER.tenant_id) == ceiling
        reset_rate_windows()
        monkeypatch.setattr(settings, "rate_limit_enabled", True)
    if scenario in ("approval", "connection"):
        from app.models.conversation_run_input import ConversationRunInput
        from app.services.execution_contract.admission import wait_for
        from tests.test_tool_connection_wait_queue_p8 import _hold, _release

        request = await request_for_run(db, worker.id)
        assert request
        await wait_for(db, request, "approval", "independent", "unchanged", worker.id)
        await db.commit()
        approval = (await db.scalars(select(Continuation).filter_by(wait_kind="approval"))).one()
        initial_input = (
            await db.scalars(select(ConversationRunInput).filter_by(run_id=worker.id))
        ).one()
        connection = await _hold(db, initial_input)
    child.queue_paused = paused or scenario in ("revoked", "expired_reply")
    await db.commit()
    if scenario in ("decision", "stop", "parent_decision", "parent_stop"):
        from app.team.history import Choice, decide
        from app.team.messages import request_user_decision
        from app.team.runtime import runtime_session
        from app.team.wakeup import try_queue

        session = await runtime_session(db, owner)
        assert session
        await request_user_decision(db, session, q.id, "조사 범위를 정해 주세요.")
        await db.commit()
        assert (
            await service.get_task(db, parent.scope, first.id)
        ).out.status == "waiting_for_decision"
        await db.refresh(q)
        if scenario in ("parent_decision", "parent_stop"):
            from tests.test_async_tasks import _end

            await _end(db, parent.run_id)
            from app.services.execution_contract.identity import ContractError
            from app.team.access import resolve, stored_pins

            with pytest.raises(ContractError):
                await resolve(
                    db,
                    team,
                    q.recipient_id,
                    await stored_pins(db, OWNER, team, q.recipient_id),
                    "send",
                )
            await db.commit()
        choice = (
            Choice(version=q.version, action="stop")
            if scenario in ("stop", "parent_stop")
            else Choice(version=q.version, action="answer", text="국내만")
        )
        wake = await decide(db, OWNER, conv.id, team.id, q.id, choice)
        await db.commit()
        if scenario in ("stop", "parent_stop"):
            assert (
                not wake
                and (await service.get_task(db, parent.scope, first.id)).out.status == "canceled"
            )
            assert await _working(db, parent) == {second.child_run_id}
            return
        assert wake and await try_queue(db, OWNER, wake)
    elif scenario == "rollback":
        from app.services.execution_contract.identity import ContractError
        from app.team import wakeup

        async def refused_hold(*args, **kwargs):
            raise ContractError("budget_exceeded")

        with monkeypatch.context() as patch:
            patch.setattr(wakeup, "reserve_input", refused_hold)
            await answer_in_active_graph(owner, q.id)
        assert not await db.scalar(select(ConversationRun.id).filter_by(parent_run_id=worker.id))
        assert not (await db.scalars(select(Continuation))).one().consumed_at
        accepted = (await db.scalars(select(Message).filter_by(question_id=q.id))).one()
        assert await wakeup.try_queue(db, OWNER, accepted.id)
    elif scenario == "streak":
        from app.team.wakeup import try_queue

        monkeypatch.setattr(settings, "inbox_auto_run_limit", 1)
        monkeypatch.setattr(settings, "inbox_auto_run_cost_limit", 10)
        await answer_in_active_graph(owner, q.id)
        accepted = (await db.scalars(select(Message).filter_by(question_id=q.id))).one()
        assert not await db.scalar(select(ConversationRun.id).filter_by(parent_run_id=worker.id))
        assert (
            await db.execute(select(Delivery.message_id, Delivery.state, Delivery.active))
        ).all() == [(q.id, "consumed", False)]
        monkeypatch.setattr(settings, "inbox_auto_run_cost_limit", 11)
        assert await try_queue(db, OWNER, accepted.id)
    elif idle:
        from app.chat_recovery.fence import claim_run_owner
        from app.models.conversation_run_input import ConversationRunInput
        from app.services.conversation_run_state import transition_run
        from app.team.wakeup import try_queue
        from tests.test_async_tasks import _end

        if scenario == "idle_rollback":
            from sqlalchemy.ext.asyncio import async_sessionmaker

            from app.team.expiry import wake_replies

            assert not await db.scalar(
                select(ConversationRun)
                .filter_by(conversation_id=conv.id)
                .where(ConversationRun.id != parent.run_id)
            )
            assert not await db.scalar(
                select(ConversationRunInput.id).filter_by(source="team_message")
            )
            assert not await db.scalar(select(Delivery.id))
            monkeypatch.setattr(activation_module, "reserve_input", original_reserve)
            factory = async_sessionmaker(db.bind, expire_on_commit=False)
            await db.commit()
            assert await wake_replies(factory, lambda ctx: factory()) == 1
            assert await wake_replies(factory, lambda ctx: factory()) == 0
        assert not await queue_reply(db, OWNER, q.id)
        activation = (
            await db.scalars(
                select(ConversationRun)
                .filter_by(conversation_id=conv.id)
                .where(ConversationRun.id != parent.run_id)
            )
        ).one()
        assert activation.status == "queued" and activation.source == "chat"
        item = (
            await db.scalars(select(ConversationRunInput).filter_by(run_id=activation.id))
        ).one()
        assert item.source == "team_message" and item.sender_run_id == worker.id
        assert q.body not in str(item.input_payload)
        assert item.execution_request_id and item.sender_task_id == first.id
        from app.conversation_gate.decisions import GateRejected
        from app.conversation_runs.inbox import StartedInput, admit_inbox_post
        from app.team.activation import valid_input

        assert await valid_input(db, OWNER, item)
        with pytest.raises(GateRejected):
            await admit_inbox_post(
                db,
                StartedInput(
                    activation, OWNER, "forged", item.input_payload, [], source="team_message"
                ),
            )
        item.sender_task_id = second.id
        assert not await valid_input(db, OWNER, item)
        item.sender_task_id = first.id
        if scenario in ("idle_failed", "idle_metadata_unavailable"):
            from tests.authz.queue_resource_fixture import queue_resource_sql

            if scenario == "idle_metadata_unavailable":
                activation.metadata_json = None
                await db.commit()
            with queue_resource_sql(db) as statements:
                await _end(db, activation.id, "failed")
            assert not any("team_messages.body" in sql.lower() for sql in statements)
            await db.refresh(q)
            assert q.decision == "canceled"
            assert not await db.scalar(select(Delivery.id).filter_by(active=True))
            released = (
                await db.scalars(
                    select(Reservation)
                    .join(Delivery, Delivery.reservation_id == Reservation.reservation_id)
                    .where(Delivery.run_id == activation.id, Delivery.message_id == q.id)
                )
            ).one()
            assert released.quote_kind == "fixed" and released.max_amount == Decimal("11")
            assert released.state == "released"
            others = await db.scalars(
                select(Reservation).where(Reservation.reservation_id != released.reservation_id)
            )
            assert all(r.quote_kind == "estimate" and r.state == "settled" for r in others)
            assert await open_agent_task_count(db, conv.id, OWNER) == 1
            assert not await try_queue(db, OWNER, q.id)
            return
        await db.commit()
        if not sessions:
            await handoff_to_worker(monkeypatch, item, activation, cfg)
        await transition_run(db, activation, "running", worker_instance_id="answer")
        assert pin_recovery_digest(activation, cfg)
        answerer = claim_run_owner(activation, "answer")
        await db.commit()
        await answer_in_active_graph(answerer, q.id)
        await db.refresh(q)
        assert q.consuming_run_id == activation.id and q.read_at and q.model_event_id
        await _end(db, activation.id)
        assert not await try_queue(db, OWNER, q.id)
    elif peer:
        with monkeypatch.context() as sibling:
            kit.meter_scripted_team(sibling, 8, 1)
            await answer_in_sibling(db, sibling, second, name, tmp_path, q, registry, seen)
    else:
        await answer_in_active_graph(owner, q.id)
    reply = (await db.scalars(select(Message).filter_by(question_id=q.id))).one()
    await db.commit()
    if scenario == "parent_done":
        from tests.test_async_tasks import _end

        await _end(db, parent.run_id)
        await db.refresh(team)
        assert not team.closed
    if scenario in ("quota", "approval", "connection", "revoked", "expired_reply"):
        from app.team.wakeup import try_queue

        assert (
            await db.execute(select(Delivery.message_id, Delivery.state, Delivery.active))
        ).all() == [(q.id, "consumed", False)]
        assert not await db.scalar(select(ConversationRun.id).filter_by(parent_run_id=worker.id))
        if scenario == "quota":
            from tests.test_async_tasks import _end

            await _end(db, competing.id)
            assert await active_run_count(db, OWNER.tenant_id) == ceiling - 1
        elif scenario == "revoked":
            from app.team.settings import TeamPolicy, read_policy, save_policy

            current = await read_policy(db, OWNER, first.child_agent_id)
            await save_policy(
                db,
                OWNER,
                first.child_agent_id,
                TeamPolicy(revision=current.revision, team_parent=False, team_peer=False),
            )
            child.queue_paused = False
        elif scenario == "expired_reply":
            await db.refresh(q)
            reply.expires_at = q.consume_before = await clock(db)
            child.queue_paused = False
            await db.flush()
            await settle(db, team)
        else:
            assert reply.state == "hold"
            assert not approval.consumed_at and connection.status == "waiting"
            if scenario == "connection":
                await _release(db, connection)
            else:
                approval.consumed_at = await clock(db)
                await db.commit()
            assert await queue_reply(db, OWNER, reply.id) is None
            await db.commit()
            if scenario == "approval":
                await _release(db, connection)
            else:
                approval.consumed_at = await clock(db)
        await db.commit()
        if scenario in ("revoked", "expired_reply"):
            assert not await try_queue(db, OWNER, reply.id)
            assert (
                await db.execute(select(Delivery.message_id, Delivery.state, Delivery.active))
            ).all() == [(q.id, "consumed", False)]
            assert len(seen) == 3
            await db.refresh(task)
            assert not task.waiting_for and not task.interrupt
            assert await open_agent_task_count(db, conv.id, OWNER) == 1
            return
        assert await try_queue(db, OWNER, reply.id)
    if paused:
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from app.team.expiry import wake_replies

        factory = async_sessionmaker(db.bind, expire_on_commit=False)
        assert reply.state == "hold"
        assert await wake_replies(factory, lambda ctx: factory()) == 0
        child.queue_paused = False
        await db.commit()
        if sessions:
            import asyncio

            from app.database import tenant_session

            async def recover():
                return await wake_replies(factory, lambda ctx: tenant_session(ctx, maker=sessions))

            if crash:
                await crash(reply.id)
            winners = sorted(await asyncio.wait_for(asyncio.gather(recover(), recover()), 30))
            assert winners == ([0, 0] if crash else [0, 1])
        else:
            assert await wake_replies(factory, lambda ctx: factory()) == 1
        assert await wake_replies(factory, lambda ctx: factory()) == 0
    resumed = (
        await db.scalars(select(ConversationRun.id).filter_by(parent_run_id=worker.id))
    ).one()
    await db.refresh(task)
    await db.refresh(reply)
    await db.commit()
    assert resumed and resumed != worker.id
    from app.models.job import Job

    assert (
        await db.scalar(select(Job.type).filter_by(resource_id=str(resumed)))
        == "conversation.run@v4"
    )
    if scenario == "streak":
        from app.conversation_runs.automatic import automatic_limit_reached

        assert not await automatic_limit_reached(db, conv.id, OWNER)
        assert await automatic_limit_reached(db, conv.id, OWNER, team_price=Decimal("0"))
        monkeypatch.setattr(settings, "inbox_auto_run_limit", 5)
        assert await automatic_limit_reached(db, conv.id, OWNER, team_price=Decimal("0.01"))
        monkeypatch.setattr(settings, "inbox_auto_run_cost_limit", 10)
    assert await queue_reply(db, OWNER, reply.id) is None
    if not peer:
        assert await _working(db, parent) == {second.child_run_id}
    from langgraph.types import Command

    from app.conversation_runs.commands import load_command, prepare_command
    from app.models.conversation_run_input import ConversationRunInput
    from tests.test_async_task_turns import _finish

    await db.commit()
    if scenario == "cancel_queued":
        from app.services.independent_job_cancellation import request_job_cancellation

        assert await request_job_cancellation(db, first, OWNER) == resumed
        await db.commit()
        receipts = (
            await db.execute(
                select(Delivery.message_id, Delivery.active, Reservation.state).join(
                    Reservation, Reservation.reservation_id == Delivery.reservation_id
                )
            )
        ).all()
        assert len(receipts) == 2 and (reply.id, False, "released") in receipts
        assert any(
            mid == q.id and not active and state in ("dispatching", "unknown")
            for mid, active, state in receipts
        )
        assert await _working(db, parent) == {second.child_run_id}
        assert len(seen) == 3
        return
    if peer:
        await slots.release_after_run(second.child_run_id, OWNER)
    else:
        await _finish(db, second.child_run_id)
    assert await _working(db, parent) == {resumed}
    queued = (await db.scalars(select(ConversationRunInput).filter_by(run_id=resumed))).one()
    command = await load_command(db, OWNER, queued, resumed)
    assert reply.body not in str(command.payload)
    child = await db.get_one(Conversation, first.child_conversation_id)
    from dataclasses import replace

    from app.conversation_runs.commands import CommandUnavailable

    for forgery in (
        replace(command, payload={"respond": {"response": "yes"}}),
        replace(command, checkpoint_id="not-the-original"),
        replace(command, payload={"team_reply_resume": {}}),
    ):
        with pytest.raises(CommandUnavailable):
            await prepare_command(
                db, forgery, conversation=child, context=OWNER, cfg=prepare.execution_cfg
            )

    prepared = await prepare_command(
        db, command, conversation=child, context=OWNER, cfg=prepare.execution_cfg
    )
    await db.commit()
    kit.SENDS.clear()
    nxt = seed(first, resumed, name)
    prepare2 = adapter.resolver(nxt, tmp_path)
    lease2, _ = await adapter.materialize(
        nxt, prepare2, {name: [AIMessage("반영 완료", id="final-answer")]}
    )
    try:
        assert prepare2.execution_cfg
        worker2 = await _run(db, resumed)
        fence2 = fence_for_run(worker2).with_config(prepare2.execution_cfg)
        await db.commit()
        if scenario in ("late", "streak"):
            from app.chat_recovery.fence import ExecutionPermissionChanged

            await db.refresh(q)
            if scenario == "late":
                q.version += 1
            await db.commit()
            with (
                run_fence_scope(fence2),
                post_marker_execution(str(resumed)),
                pytest.raises(ExecutionPermissionChanged),
            ):
                await lease2.runnable.ainvoke(
                    Command(resume=prepared.input_payload), dict(lease2.config), durability="sync"
                )
            assert len(seen) == 3
            assert not reply.read_at
            return
        with run_fence_scope(fence2), post_marker_execution(str(resumed)):
            result = await lease2.runnable.ainvoke(
                Command(resume=prepared.input_payload), dict(lease2.config), durability="sync"
            )
        assert not result.get("__interrupt__")
        assert len(seen) == (6 if peer else 4) and reply.body in seen[-1]
        await db.refresh(reply)
        await db.refresh(task)
        assert reply.read_at and reply.consuming_run_id == resumed and reply.model_event_id
        from app.models.spend_event import SpendEvent

        charge = await db.get_one(SpendEvent, (OWNER.tenant_id, reply.model_event_id))
        assert (charge.tokens_in, charge.tokens_out, charge.cost_usd) == (4, 1, Decimal("0.05"))
        assert task.state == "running" and not task.interrupt and not task.waiting_for
        assert not await unfinished(db, worker2)
        receipt = (await db.scalars(select(Delivery).filter_by(run_id=resumed))).one()
        assert not receipt.active and receipt.state == "consumed"
        assert (
            await db.scalars(
                select(Reservation.max_amount).filter_by(reservation_id=receipt.reservation_id)
            )
        ).one() == Decimal("11")
        await db.commit()
        from datetime import UTC, datetime
        from uuid import uuid4

        from app.hooks.base import ModelCharge
        from app.models.execution_contract import ChargeLink

        metrics = RunMetricsAccumulator(started_at=None)
        measured = ModelCharge(reply.model_event_id, 4, 1, 0.05, model.id, datetime.now(UTC).date())
        other = ModelCharge(uuid4(), 6, 1, 0.07, model.id, measured.usage_date)
        if scenario != "rollback":
            metrics.record_charge(measured)
        metrics.record_charge(other)
        if scenario == "repriced":
            model.cost_per_output_token = Decimal("0.02")
            await db.commit()
        with run_fence_scope(fence2):
            _, outcome = await _transition(
                resumed,
                "completed",
                tenant=OWNER,
                run_metrics=metrics,
                model_name=name,
            )
        assert outcome == "completed"
        await db.refresh(task)
        assert task.state == "completed"
        assert await open_agent_task_count(db, conv.id, OWNER) == 0
        if idle or scenario in ("parent_done", "peer_parent_done"):
            await db.refresh(team)
            assert team.closed
        hold = await db.get_one(Reservation, receipt.reservation_id, populate_existing=True)
        if scenario in ("rollback", "repriced"):
            assert hold.actual_amount is None and hold.state == "unknown"
        else:
            assert hold.actual_amount == Decimal("0.05") and hold.state in ("settled", "confirmed")
            assert (
                await db.scalars(
                    select(ChargeLink.event_id).filter_by(reservation_id=hold.reservation_id)
                )
            ).all() == [reply.model_event_id]
    finally:
        await registry.terminalize(resumed)


def record_requests(monkeypatch):
    """What every later model call is sent, as (role, text) pairs."""
    requests = []
    generate = kit.GuardedScriptedModel._generate

    def record(self, messages, *args, **kwargs):
        requests.append([(one.type, str(one.content)) for one in messages])
        return generate(self, messages, *args, **kwargs)

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", record)
    return requests


async def answer_in_sibling(db, monkeypatch, job, name, tmp_path, q, registry, seen):
    from app.agent_runtime.run_metrics import RunMetricsAccumulator
    from app.services.conversation_run_transitions import _transition

    kit.SENDS.clear()
    requests = record_requests(monkeypatch)
    second = seed(job, job.child_run_id, name)
    resolver = adapter.resolver(second, tmp_path)
    await db.commit()
    lease, _ = await adapter.materialize(
        second,
        resolver,
        {
            name: [
                call("reply_team_message", question_id=str(q.id), text="국내와 해외"),
                AIMessage("두 번째 결과", id="second-done"),
            ]
        },
    )
    try:
        assert resolver.execution_cfg
        run = await _run(db, job.child_run_id)
        fence = fence_for_run(run).with_config(resolver.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
        assert len(seen) == 5 and str(q.id) in seen[3] and "조사 기준은?" in seen[3]
        first, after_answering = requests
        assert after_answering[: len(first)] == first
        await db.refresh(q)
        assert q.consuming_run_id == job.child_run_id and q.read_at and q.model_event_id
        from datetime import UTC, datetime

        from app.hooks.base import ModelCharge
        from app.models.agent import Agent
        from app.models.execution_contract import Reservation
        from app.models.team import Delivery

        agent = await db.get_one(Agent, run.agent_id)
        metrics = RunMetricsAccumulator(started_at=None)
        metrics.record_charge(
            ModelCharge(q.model_event_id, 8, 1, 0.09, agent.model_id, datetime.now(UTC).date())
        )
        await db.commit()
        with run_fence_scope(fence):
            _, outcome = await _transition(
                run.id,
                "completed",
                tenant=OWNER,
                run_metrics=metrics,
                model_name=name,
            )
        assert outcome == "completed"
        charged = (
            await db.scalars(
                select(Reservation.actual_amount)
                .join(Delivery, Delivery.reservation_id == Reservation.reservation_id)
                .where(Delivery.message_id == q.id)
            )
        ).one()
        assert charged == Decimal("0.09")
    finally:
        await registry.terminalize(job.child_run_id)


def parent_config(run, parent):
    from dataclasses import replace
    from uuid import UUID

    from app.agent_runtime.delegated_child_control import ChildTaskLifecycle
    from app.chat_recovery.identity import child_runtime_pin
    from tests.agent_runtime.test_chat_recovery_identity import _config

    cfg = replace(
        _config(),
        org_context=OWNER,
        agent_id=str(run.agent_id),
        user_id=str(OWNER.user_id),
        thread_id=str(run.conversation_id),
        tools_config=[],
    )
    target = parent.target
    lifecycle = ChildTaskLifecycle(OWNER, run.conversation_id, UUID(target.agent_id), target.name)
    spec = {
        "name": target.name,
        "tools": [],
        "system_prompt": "verify",
        "description": target.description,
    }
    lifecycle.recovery_pin = child_runtime_pin(
        replace(cfg, agent_id=target.agent_id, run_path="subagent"), spec
    )
    cfg.subagents_config = [{**spec, "middleware": [lifecycle.middleware()]}]
    cfg.async_subagents = (target,)
    return cfg


async def handoff_to_worker(monkeypatch, item, activation, cfg):
    from unittest.mock import AsyncMock

    from app.schemas.conversation_graph_input import INBOX_INPUT_MARKER
    from app.services import conversation_run_queue_worker as queue
    from app.services.conversation_run_queue_launch import launch_claimed_input_here
    from tests.sqlite_test_engine import TestSession

    start = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr("app.database.async_session", TestSession)
        patch.setattr(queue, "resolve_agent_context", AsyncMock(return_value=cfg))
        patch.setattr(queue, "start_conversation_run", start)
        from app.team.offers import background_replies

        assert await background_replies(cfg)
        await launch_claimed_input_here(item.id, expected_run_id=activation.id)
        if not start.await_count:
            from app.database import tenant_session

            async with tenant_session(OWNER) as db:
                row = await _run(db, activation.id)
                pytest.fail(str((row.status, row.error_code)))
    start.assert_awaited_once()
    assert start.await_args and start.await_args.kwargs["moldy_source"] == "chat"
    [message] = start.await_args.kwargs["input_payload"]["messages"]
    assert message["response_metadata"] == {INBOX_INPUT_MARKER: True}
