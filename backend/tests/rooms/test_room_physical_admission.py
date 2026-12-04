"""Accepted Room runs retain the exact delivery or decided interrupt and their actor tree."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service as approvals
from app.approvals.room_questions import answer_room_connection
from app.approvals.room_waits import decide_room_approval
from app.authz.audit_actions import APPROVAL_DECIDED
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import (
    room_context_for_approval,
    room_context_for_input,
    room_context_for_question,
)
from app.conversation_gate.room_delivery import ROOM_ASSIGNMENT_FIXTURE_TEXT
from app.exceptions import NotFoundError
from app.feature_settings import ASYNC_CHILD_INSTRUCTIONS, child_instructions_allowed, with_feature
from app.models.agent import Agent
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.approval_request import ApprovalRequest
from app.models.audit_event import AuditEvent
from app.models.conversation_run import FEATURE_SNAPSHOT, ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomDelivery
from app.models.room_work_wait import RoomQuestionWait
from app.security.ag_ui_delivery_envelope import InvalidDelivery
from app.services.agent_execution_acceptance import (
    admit_room_input_execution,
    admit_room_resume_execution,
)
from app.services.conversation_run_creation import create_run_from_locked_proof
from app.services.room_queue_binding import bind_room_queue_run
from app.services.room_run_admission import issue_room_run_admission
from app.services.room_work import admit_room_request
from app.services.room_work_queue import claim_room_assignment_slot
from app.tenancy.attribution import attribute_run
from tests.conftest import make_agent
from tests.rooms.direct_work_fixture import make_direct_message, make_direct_work
from tests.rooms.room_execution_fixture import APPROVAL_ACTION, APPROVAL_PAYLOAD


async def _pending_input(db: AsyncSession) -> tuple[RoomExecutionContext, Agent]:
    work = await make_direct_work(db)
    await bind_request_authz(work.authz)
    tenant = await db.get_one(Tenant, work.actor.tenant_id)
    tenant.settings = with_feature(tenant.settings, ASYNC_CHILD_INSTRUCTIONS, False)
    await db.flush()
    assert not await child_instructions_allowed(db, work.actor)
    root = work.agents[0]
    child = await make_agent(db, model_id=root.model_id, name="Child", identity_mode="per_user")
    db.add(AgentSubAgentLink(parent_agent_id=root.id, sub_agent_id=child.id))
    message = await make_direct_message(db, work.room, work.period, [root.id])
    await db.commit()
    request = await admit_room_request(
        db, work.actor, message_id=message.id, agent_ids=[root.id], authz=work.authz
    )
    delivery = await db.scalar(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    assert delivery is not None and delivery.status == "accepted" and delivery.input_id
    input_id = delivery.input_id
    await db.commit()
    return await room_context_for_input(db, input_id, actor=work.actor, authz=work.authz), child


async def _assert_participants(
    db: AsyncSession, run: ConversationRun, context: RoomExecutionContext, child: Agent
) -> None:
    participants = {
        row.agent_id_snapshot: row
        for row in await db.scalars(
            select(ConversationRunAgent).where(ConversationRunAgent.run_id == run.id)
        )
    }
    assert set(participants) == {context.agent_id, child.id}
    root, subagent = participants[context.agent_id], participants[child.id]
    assert (root.role, root.path, root.invoker_type, root.identity_mode_at_accept) == (
        "root",
        [],
        "user",
        context.identity_mode,
    )
    assert root.resource_owner_user_id == context.agent_owner_user_id
    assert (
        root.on_behalf_of_user_id
        == root.credential_subject_user_id
        == context.credential_subject_user_id
    )
    assert (subagent.role, subagent.invoker_type, subagent.identity_mode_at_accept) == (
        "subagent",
        "subagent",
        "per_user",
    )
    assert subagent.path == [str(context.agent_id), str(child.id)]
    assert subagent.resource_owner_user_id == child.user_id
    assert subagent.on_behalf_of_user_id == subagent.credential_subject_user_id == context.user_id


@pytest.mark.parametrize(
    ("wait_kind", "tamper"),
    [("approval", False), ("connection", False), ("approval", True), ("connection", True)],
)
async def test_room_physical_start_and_decided_sibling_resume(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, wait_kind: str, tamper: bool
) -> None:
    context, child = await _pending_input(db)
    assert context.input_id is not None
    accepted = await admit_room_input_execution(db, context)
    run = await db.get_one(ConversationRun, accepted.run_id)
    assert (run.source, run.run_source, run.user_id, run.agent_id) == (
        "chat",
        "CHAT",
        context.user_id,
        context.agent_id,
    )
    assert run.input_preview is None and run.parent_run_id is None
    metadata = dict(run.metadata_json or {})
    assert FEATURE_SNAPSHOT in metadata
    assert metadata["room_assignment_id"] == str(context.assignment_id)
    assert metadata["queue_input_id"] == str(context.input_id)
    assert ROOM_ASSIGNMENT_FIXTURE_TEXT not in str(metadata)
    await _assert_participants(db, run, context, child)
    queued = await db.get_one(ConversationRunInput, context.input_id)
    queued.status, queued.run_id = "claimed", run.id
    await db.flush()
    await bind_room_queue_run(db, context, run, input_id=context.input_id)
    assignment = await db.get_one(RoomAssignment, context.assignment_id)
    assignment.status, assignment.wait_reason = "waiting", wait_kind
    run.status, run.is_active, run.interrupt_id = "interrupted", False, "other-slot"
    reviewed = "reviewed-slot"
    run.metadata_json = {**metadata, "room_interrupts": {"other-slot": True, reviewed: True}}
    expiry = datetime.now(UTC) + timedelta(hours=1)
    sibling_approval = None
    if wait_kind == "approval":

        def paused_approval(interrupt_id: str) -> ApprovalRequest:
            return ApprovalRequest(
                tenant_id=context.tenant_id,
                org_id=context.org_id,
                room_assignment_id=assignment.id,
                conversation_id=context.conversation_id,
                run_id=run.id,
                agent_id=context.agent_id,
                subject_user_id=context.user_id,
                requester_user_id=context.user_id,
                decider_user_id=context.user_id,
                interrupt_id=interrupt_id,
                namespace=[],
                source="room",
                actions=[{**APPROVAL_ACTION, "allowed_decisions": ["reject"]}],
                args_digest=approvals.args_digest(APPROVAL_PAYLOAD),
                expires_at=expiry,
                policy_hash=context.policy_hash,
                policy_version=context.policy_version,
            )

        wait = paused_approval(reviewed)
        if tamper:
            sibling_approval = paused_approval("other-slot")
            db.add(sibling_approval)
        pending = approvals.PendingInterrupt(reviewed, APPROVAL_PAYLOAD, ())
    else:
        wait = RoomQuestionWait(
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            room_id=context.room_id,
            request_id=context.request_id,
            task_id=context.task_id,
            assignment_id=assignment.id,
            conversation_id=context.conversation_id,
            run_id=run.id,
            interrupt_id=reviewed,
            target_user_id=context.user_id,
            kind="connection",
            expires_at=expiry,
        )
        pending = approvals.PendingInterrupt(reviewed, {"type": "auth_required", "attempt": 1}, ())
    db.add(wait)
    await db.commit()
    monkeypatch.setattr(
        "app.approvals.room_recording.room_checkpoint_interrupts", AsyncMock(return_value=[pending])
    )
    actor = OrgContext(context.org_id, context.tenant_id, context.user_id)
    if isinstance(wait, ApprovalRequest):
        await decide_room_approval(db, wait, decisions=[{"type": "reject"}], actor=actor)
    else:
        await answer_room_connection(db, wait.id, actor=actor, action="retry", attempt=1)
    if tamper:
        if isinstance(wait, ApprovalRequest):
            audit = await db.scalar(
                select(AuditEvent).where(
                    AuditEvent.action == APPROVAL_DECIDED, AuditEvent.target_id == str(wait.id)
                )
            )
            assert audit is not None
            assert sibling_approval is not None
            assert audit.run_id is None and "interrupt_id" not in (audit.event_metadata or {})
            audit.target_id = str(sibling_approval.id)
        else:
            wait.answer_encrypted = "invalid-test-envelope"
    await db.commit()
    assert await claim_room_assignment_slot(db, assignment.id, context=actor)
    if isinstance(wait, ApprovalRequest):
        resume = await room_context_for_approval(db, wait.id, stage="resume")
    else:
        resume = await room_context_for_question(db, wait.id, stage="resume")
    if tamper:
        with pytest.raises(NotFoundError if isinstance(wait, ApprovalRequest) else InvalidDelivery):
            await admit_room_resume_execution(db, resume)
        assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1
        return
    continued = await admit_room_resume_execution(db, resume)
    result = await db.get_one(ConversationRun, continued.run_id)
    assert (result.parent_run_id, result.source, result.interrupt_id) == (
        run.id,
        "resume",
        reviewed,
    )
    assert result.input_preview is None and result.run_source == "CHAT"
    assert result.metadata_json is not None
    assert result.metadata_json["resumed_interrupt_ids"] == [reviewed]
    assert result.metadata_json["room_assignment_id"] == str(assignment.id)
    await _assert_participants(db, result, resume, child)


@pytest.mark.parametrize(
    "tampering", ["preview", "metadata", "legacy", "parent", "source", "stale_proof"]
)
async def test_typed_room_admission_refuses_caller_supplied_run_fields(
    db: AsyncSession, tampering: str
) -> None:
    context, _ = await _pending_input(db)
    proof = await acquire_execution_proof(
        db, context, root_agent_id=context.agent_id, conversation_ids=(context.conversation_id,)
    )
    admission = await issue_room_run_admission(db, proof, context, "chat")
    if tampering == "stale_proof":
        await db.commit()
        assert context.input_id is not None
        context = await room_context_for_input(db, context.input_id)
        proof = await acquire_execution_proof(
            db, context, root_agent_id=context.agent_id, conversation_ids=(context.conversation_id,)
        )
    actual = attribute_run("chat", context, await db.get_one(Agent, context.agent_id))
    with pytest.raises(NotFoundError):
        await create_run_from_locked_proof(
            db,
            proof,
            context=context,
            agent_id=context.agent_id,
            conversation_id=context.conversation_id,
            source="start" if tampering == "source" else "chat",
            input_preview="unchecked" if tampering == "preview" else None,
            metadata={**admission.metadata, "extra": "unchecked"}
            if tampering == "metadata"
            else admission.metadata,
            allow_legacy_resume=tampering == "legacy",
            parent_run_id=UUID(int=77) if tampering == "parent" else None,
            room_admission=admission,
            attribution=actual,
        )
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 0
