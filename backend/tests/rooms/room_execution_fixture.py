"""Persist a complete room attempt, from its original human message to its physical run."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import runtime_policy_to_json
from app.approvals.service import args_digest
from app.authz.org_context import OrgContext
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.room import Room, RoomAgent, RoomMemberPeriod
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery, RoomExecutionBinding
from app.services.company_execution_settings import (
    company_resolved_policy,
    company_runtime_settings,
)
from app.tenancy.attribution import attribute_run
from tests.authz.d04_support import seed_scope
from tests.authz.e01_support import add_agent
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.direct_work_fixture import make_direct_message
from tests.rooms.member_period_fixture import seed_confirmed_membership

APPROVAL_ACTION = {"name": "review_document", "args": {"file": "summary.txt"}}
APPROVAL_PAYLOAD = {
    "action_requests": [APPROVAL_ACTION],
    "review_configs": [{"action_name": "review_document", "allowed_decisions": ["reject"]}],
}


@dataclass(frozen=True)
class ExecutionRows:
    actor: OrgContext
    agent: Agent
    room: Room
    period: RoomMemberPeriod
    roster: RoomAgent
    request: RoomRequest
    task: RoomTask
    binding: RoomExecutionBinding
    conversation: Conversation
    assignment: RoomAssignment
    input: ConversationRunInput
    delivery: RoomDelivery
    run: ConversationRun
    approval: ApprovalRequest | None


async def seed_room_execution(
    db: AsyncSession, *, actor: OrgContext, agent: Agent, waiting_approval: bool = False
) -> ExecutionRows:
    """Use the caller's active memberships, enabled feature and persisted agent; never commit."""
    scope = {"org_id": actor.org_id, "tenant_id": actor.tenant_id}
    room = Room(**scope, user_id=actor.user_id)
    db.add(room)
    [period] = await seed_confirmed_membership(db, actor.user_id, room)
    scope["room_id"] = room.id
    roster = RoomAgent(
        **scope,
        agent_id=agent.id,
        agent_id_snapshot=agent.id,
        agent_name_snapshot=agent.name,
        agent_owner_id_snapshot=agent.user_id,
    )
    db.add(roster)
    await db.flush()
    return await seed_room_task(
        db,
        actor=actor,
        agent=agent,
        room=room,
        period=period,
        roster=roster,
        waiting_approval=waiting_approval,
    )


async def seed_room_task(
    db: AsyncSession,
    *,
    actor: OrgContext,
    agent: Agent,
    room: Room,
    period: RoomMemberPeriod,
    roster: RoomAgent,
    waiting_approval: bool = False,
) -> ExecutionRows:
    """Create another independent request and physical thread on an existing room-agent lane."""
    scope = {"org_id": actor.org_id, "tenant_id": actor.tenant_id, "room_id": room.id}
    message = await make_direct_message(db, room, period, [agent.id])
    request = RoomRequest(
        **scope, message_id=message.id, requester_user_id=actor.user_id, member_period_id=period.id
    )
    db.add(request)
    await db.flush()
    task = RoomTask(**scope, request_id=request.id, initial_room_agent_id=roster.id)
    tenant = await db.get_one(Tenant, actor.tenant_id)
    policy = company_resolved_policy(agent.runtime_policy, company_runtime_settings(tenant))
    conversation = Conversation(
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
        user_id=actor.user_id,
        agent_id=agent.id,
        source=ROOM_SOURCE,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
        runtime_policy_version=policy.effective.version,
        runtime_policy_source=policy.source,
        runtime_policy_hash=policy.policy_hash,
        runtime_policy_snapshot=runtime_policy_to_json(policy.effective),
    )
    db.add_all([task, conversation])
    await db.flush()
    binding = RoomExecutionBinding(
        **scope,
        request_id=request.id,
        task_id=task.id,
        room_agent_id=roster.id,
        agent_id=agent.id,
        requester_user_id=actor.user_id,
        conversation_id=conversation.id,
        generation=1,
    )
    db.add(binding)
    await db.flush()
    attempt = await _attempt(
        db, actor, agent, binding, attempt_no=1, waiting_approval=waiting_approval
    )
    return ExecutionRows(
        actor, agent, room, period, roster, request, task, binding, conversation, *attempt
    )


async def _attempt(
    db: AsyncSession,
    actor: OrgContext,
    agent: Agent,
    binding: RoomExecutionBinding,
    *,
    attempt_no: int,
    waiting_approval: bool,
) -> tuple[
    RoomAssignment, ConversationRunInput, RoomDelivery, ConversationRun, ApprovalRequest | None
]:
    scope = {
        "tenant_id": actor.tenant_id,
        "org_id": actor.org_id,
        "room_id": binding.room_id,
        "request_id": binding.request_id,
        "task_id": binding.task_id,
    }
    conversation = await db.get_one(Conversation, binding.conversation_id)
    attribution = attribute_run("chat", actor, agent)
    assignment = RoomAssignment(
        **scope,
        room_agent_id=binding.room_agent_id,
        agent_id=agent.id,
        attempt_no=attempt_no,
        identity_mode=agent.identity_mode,
        credential_subject_user_id=attribution.credential_subject_user_id,
        binding_id=binding.id,
        status="waiting" if waiting_approval else "running",
        wait_reason="approval" if waiting_approval else None,
        policy_version=conversation.runtime_policy_version,
        policy_hash=conversation.runtime_policy_hash,
    )
    db.add(assignment)
    await db.flush()
    run = ConversationRun(
        **attribution.run_columns(),
        conversation_id=binding.conversation_id,
        agent_id=agent.id,
        user_id=actor.user_id,
        source="chat",
        status="interrupted" if waiting_approval else "running",
        is_active=not waiting_approval,
        runtime_policy_version=assignment.policy_version,
        runtime_policy_hash=assignment.policy_hash,
        interrupt_id="approval-1" if waiting_approval else None,
    )
    db.add(run)
    await db.flush()
    delivery_id = uuid5(assignment.id, "initial")
    delivery_key = str(delivery_id)
    queued = ConversationRunInput(
        id=delivery_id,
        sender_task_id=binding.task_id,
        delivery_key=delivery_key,
        conversation_id=binding.conversation_id,
        agent_id=agent.id,
        user_id=actor.user_id,
        source="chat",
        client_request_id=f"room:{delivery_id}",
        position=attempt_no,
        input_payload={
            "messages": [{"id": str(delivery_id), "role": "user", "content": "Fixture"}]
        },
        run_id=run.id,
        status="claimed",
    )
    db.add(queued)
    await db.flush()
    targets = dict(
        **scope,
        assignment_id=assignment.id,
        binding_id=binding.id,
        conversation_id=binding.conversation_id,
        input_id=queued.id,
    )
    delivery = RoomDelivery(id=delivery_id, **targets, delivery_key=delivery_key, status="accepted")
    link = RoomAssignmentRun(**targets, run_id=run.id, request_run_number=attempt_no)
    db.add(delivery)
    await db.flush()
    db.add(link)
    await db.flush()
    approval = None
    if waiting_approval:
        approval = ApprovalRequest(
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_assignment_id=assignment.id,
            conversation_id=binding.conversation_id,
            run_id=run.id,
            agent_id=agent.id,
            interrupt_id="approval-1",
            source=ROOM_SOURCE,
            subject_user_id=actor.user_id,
            decider_user_id=actor.user_id,
            requester_user_id=actor.user_id,
            args_digest=args_digest(APPROVAL_PAYLOAD),
            actions=[{**APPROVAL_ACTION, "allowed_decisions": ["reject"], "description": None}],
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            policy_version=assignment.policy_version,
            policy_hash=assignment.policy_hash,
        )
        db.add(approval)
        await db.flush()
    return assignment, queued, delivery, run, approval


async def next_room_attempt(
    db: AsyncSession, rows: ExecutionRows, *, waiting_approval: bool = False
) -> ExecutionRows:
    """Historical rows stay addressable while a later attempt has the same hidden thread."""
    rows.assignment.is_current = False
    rows.assignment.status = "canceled"
    rows.assignment.wait_reason = None
    if rows.run.is_active:
        rows.run.is_active = False
        rows.run.status = "canceled"
    await db.flush()
    attempt = await _attempt(
        db,
        rows.actor,
        rows.agent,
        rows.binding,
        attempt_no=rows.assignment.attempt_no + 1,
        waiting_approval=waiting_approval,
    )
    return ExecutionRows(
        rows.actor,
        rows.agent,
        rows.room,
        rows.period,
        rows.roster,
        rows.request,
        rows.task,
        rows.binding,
        rows.conversation,
        *attempt,
    )


async def seed_unit_room_execution(
    db: AsyncSession,
    *,
    waiting_approval: bool = False,
    agent_owner_id: UUID = TEST_USER_ID,
    identity_mode: str = "fixed",
) -> ExecutionRows:
    await seed_scope(db)
    actor = unit_context(TEST_USER_ID)
    tenant = await db.get(Tenant, actor.tenant_id)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
    agent = await add_agent(db, owner=agent_owner_id)
    agent.identity_mode = identity_mode
    await db.flush()
    return await seed_room_execution(
        db, actor=actor, agent=agent, waiting_approval=waiting_approval
    )
