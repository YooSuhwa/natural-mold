"""Bind one room assignment attempt to its private conversation and durable inbox row."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import ResolvedRuntimePolicy, runtime_policy_to_json
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import room_not_found
from app.authz.room_execution_scope import require_room_work_actor, room_context_for_assignment
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_runs.inbox import InboxReceipt, RoomAssignmentInput, post_to_inbox
from app.exceptions import ConflictError
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.room import RoomAgent
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomDelivery, RoomExecutionBinding
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
from app.services.room_conversation_history import can_inherit_room_runs
from app.services.room_work import assignment_policy_current, room_agent_runtime_policy


def _busy() -> ConflictError:
    return ConflictError("ROOM_ATTEMPT_ACTIVE", "이전 배정의 실행이 끝나지 않았습니다")


async def _can_reuse(
    db: AsyncSession,
    assignment: RoomAssignment,
    previous: RoomAssignment,
    binding: RoomExecutionBinding,
    actor: OrgContext,
) -> bool:
    if (
        assignment.force_new_conversation
        or previous.binding_id != binding.id
        or previous.agent_id != assignment.agent_id
        or previous.room_agent_id != assignment.room_agent_id
        or previous.room_work_generation != assignment.room_work_generation
        or binding.agent_id != assignment.agent_id
        or binding.room_agent_id != assignment.room_agent_id
        or binding.requester_user_id != actor.user_id
        or previous.policy_hash != assignment.policy_hash
        or previous.policy_version != assignment.policy_version
        or previous.identity_mode != assignment.identity_mode
        or previous.credential_subject_user_id != assignment.credential_subject_user_id
        or previous.outcome in ("stopped_interrupted", "stop_unconfirmed")
    ):
        return False
    conversation_id = binding.conversation_id
    donor = select(Conversation.id).where(
        Conversation.id == conversation_id,
        Conversation.source == ROOM_SOURCE,
        private_scope_predicate(Conversation, actor),
        Conversation.agent_id == assignment.agent_id,
        Conversation.agent_lifecycle_state == "active",
        Conversation.runtime_policy_hash == assignment.policy_hash,
        Conversation.runtime_policy_version == assignment.policy_version,
    )
    pending = select(ConversationRunInput.id).where(
        ConversationRunInput.conversation_id == conversation_id,
        ConversationRunInput.status == "pending",
    )
    undelivered = select(ConversationRunSteer.id).where(
        ConversationRunSteer.conversation_id == conversation_id,
        ConversationRunSteer.status.in_(("pending", "held", "needs_review")),
    )
    if not await db.scalar(select(donor.exists() & ~or_(pending.exists(), undelivered.exists()))):
        return False
    return await can_inherit_room_runs(db, binding, actor)


async def _bind_attempt(
    db: AsyncSession,
    assignment: RoomAssignment,
    actor: OrgContext,
    policy: ResolvedRuntimePolicy,
) -> RoomExecutionBinding:
    latest = await db.scalar(
        select(RoomExecutionBinding)
        .where(RoomExecutionBinding.task_id == assignment.task_id)
        .order_by(RoomExecutionBinding.generation.desc())
        .limit(1)
    )
    if assignment.attempt_no > 1:
        previous = await db.scalar(
            select(RoomAssignment).where(
                RoomAssignment.task_id == assignment.task_id,
                RoomAssignment.attempt_no == assignment.attempt_no - 1,
            )
        )
        if (
            previous is None
            or previous.is_current
            or previous.status not in ("completed", "failed", "canceled", "rejected")
        ):
            raise _busy()
        if latest is not None:
            active = select(ConversationRun.id).where(
                ConversationRun.conversation_id == latest.conversation_id,
                ConversationRun.is_active.is_(True),
            )
            if await db.scalar(select(active.exists())):
                raise _busy()
            if await _can_reuse(db, assignment, previous, latest, actor):
                return latest
    elif latest is not None:
        raise room_not_found()

    admitted_name = await db.scalar(
        select(RoomAgent.agent_name_snapshot).where(
            RoomAgent.id == assignment.room_agent_id,
            RoomAgent.room_id == assignment.room_id,
            RoomAgent.agent_id == assignment.agent_id,
            RoomAgent.tenant_id == actor.tenant_id,
            RoomAgent.org_id == actor.org_id,
        )
    )
    if admitted_name is None:
        raise room_not_found()
    conversation = Conversation(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        user_id=actor.user_id,
        agent_id=assignment.agent_id,
        agent_name_snapshot=admitted_name,
        last_activity_at=datetime.now(UTC),
        source=ROOM_SOURCE,
        runtime_policy_snapshot=runtime_policy_to_json(policy.effective),
        runtime_policy_source=policy.source,
        runtime_policy_version=policy.effective.version,
        runtime_policy_hash=policy.policy_hash,
    )
    db.add(conversation)
    await db.flush()
    binding = RoomExecutionBinding(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=assignment.room_id,
        task_id=assignment.task_id,
        request_id=assignment.request_id,
        agent_id=assignment.agent_id,
        room_agent_id=assignment.room_agent_id,
        requester_user_id=actor.user_id,
        conversation_id=conversation.id,
        generation=latest.generation + 1 if latest else 1,
    )
    db.add(binding)
    await db.flush()
    return binding


async def deliver_room_input(
    db: AsyncSession,
    delivery_id: UUID,
    *,
    actor: OrgContext,
    authz: AuthzService | None = None,
) -> InboxReceipt:
    """Record a frozen direct request; the caller commits input, delivery and binding together."""
    room_id = await db.scalar(
        select(RoomDelivery.room_id).where(
            RoomDelivery.id == delivery_id,
            RoomDelivery.tenant_id == actor.tenant_id,
            RoomDelivery.org_id == actor.org_id,
        )
    )
    if room_id is None:
        raise room_not_found()
    await lock_room_command(db, actor, room_id)
    record = (
        await db.execute(
            select(RoomDelivery, RoomAssignment, RoomRequest)
            .join(RoomAssignment, RoomAssignment.id == RoomDelivery.assignment_id)
            .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
            .where(
                RoomDelivery.id == delivery_id,
                RoomAssignment.room_id == room_id,
                RoomAssignment.is_current.is_(True),
                RoomRequest.requester_user_id == actor.user_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if record is None:
        raise room_not_found()
    delivery, assignment, request = record
    _, period, agent = await require_room_work_actor(
        db, actor, room_id, assignment.agent_id, authz=authz
    )
    if request.member_period_id != period.id or delivery.status not in ("pending", "accepted"):
        raise room_not_found()
    if delivery.status == "pending":
        if (
            assignment.status != "running"
            or assignment.wait_reason is not None
            or assignment.binding_id is not None
        ):
            raise room_not_found()
        if not await assignment_policy_current(
            db, assignment, agent, requester_user_id=actor.user_id
        ):
            raise ConflictError(
                "ROOM_ASSIGNMENT_POLICY_CHANGED", "배정한 뒤 실행 정책이 변경됐습니다"
            )
        policy = await room_agent_runtime_policy(
            db, agent, tenant_id=actor.tenant_id, org_id=actor.org_id
        )
        binding = await _bind_attempt(db, assignment, actor, policy)
        assignment.binding_id = binding.id
        await db.flush()
    else:
        if delivery.binding_id is None or assignment.binding_id != delivery.binding_id:
            raise room_not_found()
        binding = await db.get_one(RoomExecutionBinding, delivery.binding_id)

    execution = await room_context_for_assignment(
        db,
        assignment.id,
        actor=actor,
        conversation_id=binding.conversation_id,
        authz=authz,
    )
    if delivery.status == "pending":
        conversation, _, _ = await ensure_conversation_runtime_policy(
            db, ConversationPolicyTarget(binding.conversation_id, execution)
        )
        if (conversation.runtime_policy_hash, conversation.runtime_policy_version) != (
            assignment.policy_hash,
            assignment.policy_version,
        ):
            raise ConflictError(
                "ROOM_ASSIGNMENT_POLICY_CHANGED", "대화와 배정의 실행 정책이 다릅니다"
            )
        conversation.queue_paused = False
        conversation.queue_paused_at = None
    receipt = await post_to_inbox(db, RoomAssignmentInput(execution, delivery.id))
    if delivery.status == "pending":
        delivery.binding_id = binding.id
        delivery.conversation_id = binding.conversation_id
        delivery.input_id = receipt.queued.id
        delivery.status = "accepted"
        await db.flush()
    return receipt
