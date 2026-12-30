"""An agent can request peer work only from its own currently fenced room attempt."""

from dataclasses import replace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.approvals.tool_modes import AuditTarget, ToolApprovalPlan
from app.chat_recovery.fence import RunOwnershipLost, run_fence_scope
from app.conversation_gate.decisions import GateRejected
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment
from app.services.room_peer_delegations import admit_peer_question
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.room_model_supplement_fixture import start_supplement_room
from tests.rooms.test_room_retry_versions import scene as scene


async def test_duplicate_calls_reuse_the_sealed_receipt_and_require_the_current_owner(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "off")
    target = scene.agents[1].id
    plan = ToolApprovalPlan(
        "chat",
        audit=AuditTarget(
            room.tenant_id, room.org_id, room.user_id, str(room.agent_id), str(room.conversation_id)
        ),
    )
    question = "Check the previous month's source"
    with run_fence_scope(fence):
        async with TestSession() as db:
            row = await admit_peer_question(
                db,
                room,
                policy,
                plan,
                target_id=target,
                call_id="call_17",
                question=question,
                authz=scene.authz,
            )
            assert row.status == "accepted" and row.depth == 1
            assert (
                row.parent_assignment_id == room.assignment_id and row.parent_run_id == room.run_id
            )
            assert row.target_agent_id == target and question not in row.question_encrypted
            receipt_id = row.id
            await db.commit()
        async with TestSession() as db:
            row = await admit_peer_question(
                db,
                room,
                policy,
                plan,
                target_id=target,
                call_id="call_17",
                question=question,
                authz=scene.authz,
            )
            assert row.id == receipt_id
        async with TestSession() as db:
            with pytest.raises(GateRejected):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id="call_17",
                    question="different question",
                    authz=scene.authz,
                )
        async with TestSession() as db:
            with pytest.raises(GateRejected):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=room.agent_id,
                    call_id="call_18",
                    question=question,
                    authz=scene.authz,
                )
    with run_fence_scope(replace(fence, owner_token=uuid4())):
        async with TestSession() as db:
            with pytest.raises(RunOwnershipLost):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id="call_19",
                    question=question,
                    authz=scene.authz,
                )
    from app.chat_recovery.fence import claim_run_owner
    from app.models.conversation_run import ConversationRun

    async with TestSession() as db:
        run = await db.get_one(ConversationRun, fence.run_id, with_for_update=True)
        replacement = claim_run_owner(run, "replacement-worker")
        await db.commit()
    for owner in (fence, replacement):
        with run_fence_scope(owner):
            async with TestSession() as db:

                async def replay() -> RoomPeerDelegation:
                    return await admit_peer_question(
                        db,
                        room,
                        policy,
                        plan,
                        target_id=target,
                        call_id="call_17",
                        question=question,
                        authz=scene.authz,
                    )

                if owner == fence:
                    with pytest.raises(RunOwnershipLost):
                        await replay()
                else:
                    receipt = await replay()
                    assert receipt.id == receipt_id
                    assert receipt.owner_generation == replacement.generation
                    await db.commit()
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(RoomPeerDelegation)) == 1
        assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 1


async def test_current_company_policy_parks_before_any_child_and_blocks_a_disabled_target(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.resource_policy import ResourcePolicy

    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "off")
    target = scene.agents[1].id
    plan = ToolApprovalPlan(
        "chat",
        audit=AuditTarget(
            room.tenant_id, room.org_id, room.user_id, str(room.agent_id), str(room.conversation_id)
        ),
    )
    async with TestSession() as db:
        entry = ResourcePolicy(
            tenant_id=room.tenant_id,
            resource_key="builtin:task",
            default_mode="when",
            allowed_modes=["when"],
            rule={
                "all": [
                    {
                        "source": "args",
                        "path": "/description",
                        "op": "starts_with",
                        "value": "Publish",
                    }
                ]
            },
        )
        db.add(entry)
        await db.commit()
    with run_fence_scope(fence):
        for call_id, question, expected in [
            ("call_20", "Publish this report", "approval"),
            ("call_21", "Count the sources", "accepted"),
        ]:
            async with TestSession() as db:
                row = await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id=call_id,
                    question=question,
                    authz=scene.authz,
                )
                assert row.status == expected and row.child_assignment_id is None
                await db.commit()
        async with TestSession() as db:
            db.add(
                ResourcePolicy(
                    tenant_id=room.tenant_id, resource_key=f"agent:{target}", enabled=False
                )
            )
            await db.commit()
        async with TestSession() as db:
            with pytest.raises(GateRejected):
                await admit_peer_question(
                    db,
                    room,
                    policy,
                    plan,
                    target_id=target,
                    call_id="call_21",
                    question="Count the sources",
                    authz=scene.authz,
                )
            assert await db.scalar(select(func.count()).select_from(RoomPeerDelegation)) == 2
            assert await db.scalar(select(func.count()).select_from(RoomAssignment)) == 1


def test_named_legacy_company_ask_matches_the_agent_label_not_only_its_runtime_name() -> None:
    from app.guardrails.tool_risk import ToolRiskPolicy
    from app.models.agent import Agent
    from app.services.room_peer_delegations import peer_decision

    agent = Agent(id=uuid4(), name="조사 담당", runtime_name="researcher")
    plan = ToolApprovalPlan("chat", company=ToolRiskPolicy({}, frozenset({agent.name})))
    assert peer_decision(plan, agent, "check the source") == "ask"


@pytest.mark.parametrize("outcome", ["replied", "cancel_during_child", "cancel_after_result"])
async def test_child_receives_only_its_authenticated_question_in_a_new_automatic_turn(
    outcome: str,
    room_share_sessions: None,
    scene: DirectWork,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.authz.conversation_agent_checks import bind_request_authz
    from app.authz.room_execution_scope import room_context_for_input
    from app.models.conversation_run import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.model import Model
    from app.models.room_work_execution import RoomAssignmentRun
    from app.services.conversation_run_queue_claim import claim_next_input
    from app.services.room_peer_child import start_parked_peer_child
    from app.services.room_work import dispatch_room_assignment
    from app.services.tool_request_plan import continues_a_request
    from tests.authz.f05_support import secret
    from tests.authz.h01_support import tuples
    from tests.rooms.direct_work_fixture import direct_work_authz

    async with TestSession() as db:
        model = await db.get_one(Model, scene.agents[0].model_id)
        credential = await secret(db, scene.actor.user_id, "room-peer-resume-fixture", "openai")
        model.provider, model.default_credential_id = "openai", credential.id
        await db.commit()
    rights = tuples(
        scene.actor.user_id,
        ("can_use", f"llm_model:{model.id}"),
        ("can_use", f"credential:{credential.id}"),
    )
    scene = replace(scene, authz=direct_work_authz(scene.room, scene.agents, extra=rights))
    await bind_request_authz(scene.authz)
    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "off")
    plan = ToolApprovalPlan(
        "chat",
        audit=AuditTarget(
            room.tenant_id, room.org_id, room.user_id, str(room.agent_id), str(room.conversation_id)
        ),
    )
    question = "Find the original count for this month"
    with run_fence_scope(fence):
        async with TestSession() as db:
            receipt = await admit_peer_question(
                db,
                room,
                policy,
                plan,
                target_id=scene.agents[1].id,
                call_id="peer_question_12",
                question=question,
                authz=scene.authz,
            )
            await db.commit()
    from langgraph.types import Interrupt

    from app.approvals.room_native_peer import from_native_peer

    task = str(uuid4())
    native = {"type": "room_peer_wait", "receipt_id": str(receipt.id)}
    marker = {"type": "room_peer_wait"}
    slot_id = Interrupt.from_ns(None, f"tools:{task}").id
    assert from_native_peer(slot_id, marker, (), native, task) is not None
    assert from_native_peer(slot_id, marker, ("nested",), native, task) is None
    assert from_native_peer(slot_id, marker, (), {**native, "question": question}, task) is None
    assert from_native_peer(slot_id, marker, (), native, str(uuid4())) is None

    from langgraph.checkpoint.memory import InMemorySaver

    from app.models.conversation import Conversation
    from app.services.conversation_run_state import transition_run
    from tests.test_ag_ui_pending_checkpoint import PausedChat, ask

    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, fence.run_id)
        conversation = await db.get_one(Conversation, room.conversation_id)
        paused = PausedChat(db, run, conversation, room, saver)
        graph = paused.graph(tools=ask({"type": "room_peer_wait", "receipt_id": str(receipt.id)}))
        state = await graph.ainvoke({"answers": []}, paused.config())
        [slot] = state["__interrupt__"]
        await transition_run(db, run, "interrupted", interrupt_id=slot.id)
        await db.commit()
        current = await db.get_one(RoomAssignment, room.assignment_id, populate_existing=True)
        assert (current.status, current.wait_reason) == ("waiting", "peer_reply")
        await db.refresh(run)
        assert (run.metadata_json or {})["room_peer_wait"] == {
            "receipt": str(receipt.id),
            "interrupt": slot.id,
        }
    from app.services import room_peer_recovery

    monkeypatch.setattr(room_peer_recovery, "current_authz", lambda: scene.authz)
    await room_peer_recovery.recover_parked_peer_children()
    await room_peer_recovery.recover_parked_peer_children()
    async with TestSession() as db:
        row = await db.get_one(RoomPeerDelegation, receipt.id)
        assert row.child_assignment_id is not None
        child = await db.get_one(RoomAssignment, row.child_assignment_id)
        assert child.room_id == room.room_id and child.request_id == room.request_id
        assert child.task_id != room.task_id and child.agent_id == scene.agents[1].id
        child_id = child.id
        await db.commit()
    if outcome == "replied":
        from app.services.room_active_assignments import active_assignments
        from app.services.room_assignment_status_journal import project_room_statuses
        from app.services.room_timeline_scope import timeline_scope

        async with TestSession() as db:
            await project_room_statuses(db, scene.actor, room.room_id)
            scope = await timeline_scope(db, scene.actor, room_id=room.room_id, authz=scene.authz)
            plain = await active_assignments(db, scene.actor, scope)
            plain_parent = next(
                row for row in plain.items if row.assignment_id == room.assignment_id
            )
            active = await active_assignments(db, scene.actor, scope, include_collaboration=True)
            parent_card = next(
                row for row in active.items if row.assignment_id == room.assignment_id
            )
            assert plain_parent.collaboration is None
            assert plain_parent.wait_reason == parent_card.wait_reason == "peer_reply"
            assert parent_card.collaboration is not None
            [exchange] = parent_card.collaboration.peer_exchanges
            assert exchange.recipient.id == scene.agents[1].id
            assert exchange.detail_assignment_id == child_id and not exchange.replied
            assert parent_card.collaboration.request_id == room.request_id
            body = exchange.model_dump(by_alias=True, exclude_none=True)
            assert "question" not in body and "reply" not in body
            from unittest.mock import AsyncMock

            from app.authz.room_access import room_not_found
            from app.exceptions import AppError
            from app.services.office_work_record import (
                read_office_work_record,
                verify_office_record_audience,
            )
            from app.services.room_agent_history import agent_history

            target = scene.agents[1].id
            history = await agent_history(db, scene.actor, scope, target, True, 0, 10)
            [task] = history.items
            assert task.assignment.id == child_id and task.assignment.detail_allowed
            assert not task.result_ids
            record = await read_office_work_record(db, scene.actor, scope, child_id, 1)
            assert record.moments and not record.runs
            assert set(record.model_dump()) == {"assignment_id", "attempt_no", "moments", "runs"}
            await verify_office_record_audience(db, scene.actor, scope, record)
            with monkeypatch.context() as revoked:
                for service in ("room_timeline_assignments", "office_work_record"):
                    revoked.setattr(
                        f"app.services.{service}.assignment_detail_authority",
                        AsyncMock(side_effect=room_not_found()),
                    )
                denied = await agent_history(db, scene.actor, scope, target, True, 0, 10)
                assert not denied.items
                hidden = await read_office_work_record(db, scene.actor, scope, child_id, 1)
                assert not hidden.moments and not hidden.runs
                with pytest.raises(AppError) as exc:
                    await verify_office_record_audience(db, scene.actor, scope, record)
                assert exc.value.status == 404
    async with TestSession() as db:
        replay = await start_parked_peer_child(db, scene.actor, receipt.id, authz=scene.authz)
        assert replay.id == child_id
        delivery = await dispatch_room_assignment(db, child_id, authz=scene.authz)
        assert delivery.input_id and delivery.conversation_id != room.conversation_id
        queued = await db.get_one(ConversationRunInput, delivery.input_id)
        assert queued.source == "room_peer_question"
        assert (queued.sender_task_id, queued.sender_conversation_id, queued.sender_run_id) == (
            room.task_id,
            room.conversation_id,
            room.run_id,
        )
        messages = queued.input_payload["messages"]
        assert isinstance(messages, list) and len(messages) == 1
        assert isinstance(messages[0], dict)
        assert messages[0]["content"] == f"룸 동료 에이전트가 보낸 질문입니다.\n\n{question}"
        await db.commit()
    from app.exceptions import AppError

    queued_id = queued.id
    async with TestSession() as db:
        wrong = await db.get_one(ConversationRunInput, queued_id)
        wrong.sender_run_id = uuid4()
        await db.flush()
        with pytest.raises(AppError) as forged:
            await room_context_for_input(db, queued_id, actor=scene.actor, authz=scene.authz)
        assert forged.value.status == 404
    async with TestSession() as db:
        wrong = await db.get_one(ConversationRunInput, queued_id)
        wrong.source, wrong.sender_task_id = "chat", child.task_id
        wrong.sender_run_id = wrong.sender_conversation_id = None
        await db.flush()
        with pytest.raises(AppError) as impersonated:
            await room_context_for_input(db, queued_id, actor=scene.actor, authz=scene.authz)
        assert impersonated.value.status == 404
    async with TestSession() as db:
        ctx = await room_context_for_input(db, queued.id, actor=scene.actor, authz=scene.authz)
        claim = await claim_next_input(db, conversation_id=ctx.conversation_id, context=ctx)
        assert claim is not None
        assert not continues_a_request(claim.run)
        link = (
            await db.scalars(
                select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == claim.run.id)
            )
        ).one()
        assert link.turn_kind == "automatic" and not link.room_output_public_eligible
        from app.chat_recovery.fence import claim_run_owner

        await transition_run(db, claim.run, "running")
        child_fence = claim_run_owner(claim.run, "room-peer-worker")
        await db.commit()

    from app.authz.room_execution_scope import recheck_room_execution, room_context_for_run

    async with TestSession() as db:
        child_ctx = await room_context_for_run(
            db, claim.run.id, actor=scene.actor, authz=scene.authz
        )
        await recheck_room_execution(db, child_ctx, authz=scene.authz, before_model=True)
        from app.conversation_gate.room_instructions import read_run_instructions

        directions = await read_run_instructions(db, child_ctx)
        assert directions and "returned to the colleague automatically" in directions
        assert "only one tool at a time" in directions
    from app.agent_runtime.room_peer_tool import peer_targets

    child_plan = replace(
        plan,
        audit=AuditTarget(
            child_ctx.tenant_id,
            child_ctx.org_id,
            child_ctx.user_id,
            str(child_ctx.agent_id),
            str(child_ctx.conversation_id),
        ),
    )
    with run_fence_scope(child_fence):
        async with TestSession() as db:
            offered = dict(await peer_targets(db, child_ctx, policy, child_plan, scene.authz))
            assert str(room.agent_id) not in offered and str(child_ctx.agent_id) not in offered
            with pytest.raises(GateRejected):
                await admit_peer_question(
                    db,
                    child_ctx,
                    policy,
                    child_plan,
                    target_id=room.agent_id,
                    call_id="call_back_to_parent",
                    question="Ask the parent again",
                    authz=scene.authz,
                )
            assert await db.scalar(select(func.count()).select_from(RoomPeerDelegation)) == 1
    if outcome != "cancel_during_child":
        from app.models.room_work_wait import RoomQuestionWait
        from app.services.room_result_recovery import recover_room_result
        from tests.rooms.test_room_supplement_result_source import _finish, _Physical

        physical = _Physical(scene, client, child_ctx, claim.run.id, policy, child_fence)
        result, _ = await _finish(physical, ["peer-final"])
        assert result is not None
        result_id = await recover_room_result(scene.actor, claim.run.id)
        assert result_id
        if outcome == "cancel_after_result":
            from app.models.room_work import RoomRequest
            from app.services.room_peer_summary import peer_exchanges
            from app.services.room_timeline_scope import timeline_scope
            from tests.rooms.test_room_message_commands import send

            response = await send(
                client, str(room.room_id), "room_cancel", assignmentId=str(room.assignment_id)
            )
            response.raise_for_status()
            await room_peer_recovery.recover_parked_peer_children()
            await room_peer_recovery.recover_parked_peer_children()
            async with TestSession() as db:
                parent = await db.get_one(RoomAssignment, room.assignment_id)
                wait = await db.get_one(RoomQuestionWait, receipt.id)
                assert (
                    parent.status == "canceled"
                    and not wait.resumed_run_id
                    and not wait.answer_encrypted
                )
                request = await db.get_one(RoomRequest, room.request_id)
                scope = await timeline_scope(
                    db,
                    scene.actor,
                    room_id=room.room_id,
                    thread_id=request.message_id,
                    authz=scene.authz,
                )
                (late,) = await peer_exchanges(db, scene.actor, scope, parent, request)
                assert late.late and not late.replied and late.reply == "Checked answer 1."
                from app.services.room_active_assignments import read_office_collaboration
                from app.services.room_assignment_status_journal import project_room_statuses

                await project_room_statuses(db, scene.actor, room.room_id)
                overview = await timeline_scope(
                    db, scene.actor, room_id=room.room_id, authz=scene.authz
                )
                [completed] = (
                    await read_office_collaboration(db, scene.actor, overview, (parent.id,))
                ).assignments
                assert completed.id == parent.id and completed.status == "canceled"
                [public_peer] = completed.peer_exchanges
                assert public_peer.id == late.id and public_peer.late and not public_peer.replied
                fields = public_peer.model_dump(mode="json", by_alias=True, exclude_none=True)
                assert "question" not in fields and "reply" not in fields
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(RoomAssignmentRun)
                        .where(RoomAssignmentRun.assignment_id == parent.id)
                    )
                    == 1
                )
            return
        await room_peer_recovery.recover_parked_peer_children()
        await room_peer_recovery.recover_parked_peer_children()
        async with TestSession() as db:
            parent = await db.get_one(RoomAssignment, room.assignment_id)
            reply = await db.get_one(RoomQuestionWait, receipt.id)
            assert (parent.status, parent.wait_reason) == ("queued", "turn")
            assert reply.status == "answered" and reply.answer_encrypted
            await dispatch_room_assignment(db, parent.id, authz=scene.authz)
            await db.commit()
            await db.refresh(reply)
            assert reply.status == "resumed" and reply.resumed_run_id is not None
            resumed = await db.get_one(ConversationRun, reply.resumed_run_id)
            assert (
                resumed.parent_run_id == room.run_id
                and resumed.conversation_id == room.conversation_id
            )
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(ConversationRun)
                    .where(ConversationRun.parent_run_id == room.run_id)
                )
                == 1
            )
            from app.agent_runtime.runtime_config import AgentConfig
            from app.conversation_runs import commands
            from app.services.room_work_resume import verify_room_resume_input

            resumed_input = (
                await db.scalars(
                    select(ConversationRunInput).where(ConversationRunInput.run_id == resumed.id)
                )
            ).one()
            context = await room_context_for_run(
                db, resumed.id, input_id=resumed_input.id, authz=scene.authz
            )
            pinned = await verify_room_resume_input(db, context, resumed_input)
            opened = await commands.load_command(db, context, resumed_input, resumed.id)
            conversation = await db.get_one(Conversation, room.conversation_id)
            cfg = AgentConfig(
                "openai",
                "fixture",
                None,
                None,
                "",
                [],
                str(conversation.id),
                org_context=context,
                conversation_gate=pinned,
            )
            prepared = await commands.prepare_command(
                db, opened, conversation=conversation, context=context, cfg=cfg
            )
            assert prepared.input_payload == {
                slot.id: {
                    "room_peer_reply": str(result_id),
                    "digest": opened.payload["room_answer_decision"]["digest"],
                }
            }
        return
    async with TestSession() as db:
        parent = await db.get_one(RoomAssignment, room.assignment_id)
        parent.status, parent.wait_reason = "canceled", None
        await db.commit()
    async with TestSession() as db:
        with pytest.raises(AppError) as denied:
            await recheck_room_execution(db, child_ctx, authz=scene.authz, before_tool=True)
        assert denied.value.status == 404
