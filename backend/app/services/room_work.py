"""Turn an admitted room message into independently recoverable target assignments.

Callers own the transaction. A single eligible target enters the native inbox in
that transaction. Fan-out freezes all targets first; each later delivery takes
its own requester execution proof and transaction.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import ResolvedRuntimePolicy
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.room_execution_scope import room_context_for_assignment
from app.authz.service import AuthzService
from app.conversation_gate.room_delivery import require_admitted_room_message
from app.exceptions import ConflictError, ValidationError
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.organization import Tenant
from app.models.room import Room, RoomAgent
from app.models.room_automation import RoomAutomation, RoomAutomationEvent
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.room_work_execution import RoomDelivery
from app.services.company_execution_settings import (
    company_resolved_policy,
    company_runtime_settings,
)
from app.services.room_result_grade import assignment_output_eligible
from app.services.room_terminal_supplements import rotation_supplement
from app.services.room_work_authorization import authorizing_command_query
from app.services.room_work_budget import (
    DISPATCH_WAIT_BUDGET_REASONS,
    RoomBudgetExceeded,
    check_assignment_budget,
    check_dispatch_budget,
    freeze_request_budget,
)
from app.services.room_work_queue import claim_room_assignment_slot


def _changed() -> ConflictError:
    return ConflictError("ROOM_ASSIGNMENT_CHANGED", "작업의 현재 배정이 변경되었습니다.")


async def _request_actor(db: AsyncSession, request: RoomRequest) -> OrgContext:
    return await resolve_private_actor(
        db, PrivateResourceActor(request.requester_user_id, request.org_id, request.tenant_id)
    )


async def _target(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    agent_id: UUID,
    *,
    member_period_id: UUID | None = None,
    authz: AuthzService | None,
) -> tuple[RoomAgent, Agent]:
    state = await load_room_work_actor(
        db, actor, room_id, agent_id, authz or current_authz(), include_policy=False
    )
    require_room_writable(state)
    if member_period_id is not None and state.period.id != member_period_id:
        raise room_not_found()
    return state.roster, state.agent


async def room_agent_runtime_policy(
    db: AsyncSession, agent: Agent, *, tenant_id: UUID, org_id: UUID
) -> ResolvedRuntimePolicy:
    # Room authorization loads only identity columns. Fetch the policy explicitly
    # in the protected scope; accessing a deferred ORM attribute here cannot await.
    tenant, stored_policy = (
        (
            await db.execute(
                select(Tenant, Agent.runtime_policy)
                .join(Agent, Agent.tenant_id == Tenant.id)
                .where(Tenant.id == tenant_id, Agent.org_id == org_id, Agent.id == agent.id)
            )
        )
        .tuples()
        .one()
    )
    return company_resolved_policy(stored_policy, company_runtime_settings(tenant))


async def assignment_policy_current(
    db: AsyncSession,
    assignment: RoomAssignment,
    agent: Agent,
    *,
    requester_user_id: UUID,
) -> bool:
    """Revalidate the runtime capabilities and credential subject pinned at assignment."""
    current_generation = await db.scalar(
        select(Room.work_generation).where(
            Room.id == assignment.room_id,
            Room.org_id == assignment.org_id,
            Room.tenant_id == assignment.tenant_id,
        )
    )
    if assignment.room_work_generation != current_generation:
        return False
    policy = await room_agent_runtime_policy(
        db, agent, tenant_id=assignment.tenant_id, org_id=assignment.org_id
    )
    subject_id = agent.user_id if agent.identity_mode == "fixed" else requester_user_id
    return (
        assignment.policy_hash == policy.policy_hash
        and assignment.policy_version == policy.effective.version
        and assignment.identity_mode == agent.identity_mode
        and assignment.credential_subject_user_id == subject_id
    )


async def _new_attempt(
    db: AsyncSession,
    actor: OrgContext,
    request: RoomRequest,
    task: RoomTask,
    invitation: RoomAgent,
    agent: Agent,
    *,
    authz: AuthzService | None,
    attempt_no: int,
    input_version: int | None,
    supplement_id: UUID | None = None,
    force_new_conversation: bool = False,
) -> RoomAssignment:
    room_generation = (
        await db.execute(
            select(Room.work_generation).where(
                Room.id == request.room_id,
                Room.org_id == request.org_id,
                Room.tenant_id == request.tenant_id,
            )
        )
    ).scalar_one()
    policy = await room_agent_runtime_policy(
        db, agent, tenant_id=request.tenant_id, org_id=request.org_id
    )
    from app.conversation_gate.room_instructions import current_instruction_pin
    from app.services.room_file_materials import authorize_assignment_materials

    assignment = RoomAssignment(
        id=uuid5(task.id, f"attempt:{attempt_no}"),
        tenant_id=request.tenant_id,
        org_id=request.org_id,
        room_id=request.room_id,
        request_id=request.id,
        task_id=task.id,
        input_message_id=request.message_id if input_version is not None else None,
        input_version=input_version,
        supplement_id=supplement_id,
        room_agent_id=invitation.id,
        room_work_generation=room_generation,
        instruction_version_id=await current_instruction_pin(db, request),
        agent_id=agent.id,
        attempt_no=attempt_no,
        is_current=True,
        status="queued",
        wait_reason="turn",
        queue_priority=0,
        queued_at=datetime.now(UTC),
        force_new_conversation=force_new_conversation,
        policy_version=policy.effective.version,
        policy_hash=policy.policy_hash,
        identity_mode=agent.identity_mode,
        credential_subject_user_id=(
            agent.user_id if agent.identity_mode == "fixed" else request.requester_user_id
        ),
    )
    await authorize_assignment_materials(db, actor, assignment=assignment, authz=authz)
    assignment.room_output_public_eligible = await assignment_output_eligible(
        db, assignment, request
    )
    db.add(assignment)
    await db.flush()
    delivery_id = uuid5(assignment.id, "initial")
    db.add(
        RoomDelivery(
            id=delivery_id,
            tenant_id=request.tenant_id,
            org_id=request.org_id,
            room_id=request.room_id,
            request_id=request.id,
            task_id=task.id,
            assignment_id=assignment.id,
            delivery_key=str(delivery_id),
            status="pending",
        )
    )
    await db.flush()
    return assignment


async def create_room_request(
    db: AsyncSession,
    actor: OrgContext,
    message: RoomMessage,
    period_id: UUID,
    *,
    automation: tuple[RoomAutomationEvent, RoomAutomation] | None = None,
) -> RoomRequest:
    """Freeze the budget of a newly admitted post inside its command transaction."""
    request = RoomRequest(
        id=uuid5(message.id, "request"),
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=message.room_id,
        message_id=message.id,
        input_version=message.current_version,
        requester_user_id=actor.user_id,
        member_period_id=period_id,
    )
    if automation is not None:
        event, grant = automation
        if (
            event.automation_id != grant.id
            or grant.status != "active"
            or (grant.room_id, grant.tenant_id, grant.org_id, grant.user_id, grant.member_period_id)
            != (message.room_id, actor.tenant_id, actor.org_id, actor.user_id, period_id)
            or message.client_request_id != str(event.id)
            or message.target_agent_ids != [str(grant.agent_id)]
        ):
            raise room_not_found()
        request.automation_event_id, request.max_cost_usd = event.id, grant.max_cost_usd
        request.max_assignments = 1
    db.add(request)
    await db.flush()
    await freeze_request_budget(db, request)
    return request


async def admit_room_request(
    db: AsyncSession,
    actor: OrgContext,
    *,
    message_id: UUID,
    agent_ids: Sequence[UUID],
    authz: AuthzService | None = None,
    automation: tuple[RoomAutomationEvent, RoomAutomation] | None = None,
) -> RoomRequest:
    """Materialize exactly the target set of the author's admitted, stored command."""
    targets = sorted(set(agent_ids))
    if not targets:
        raise ValidationError("ROOM_WORK_TARGETS_REQUIRED", "작업을 맡길 에이전트를 선택하세요.")
    source = select(RoomMessage).where(
        RoomMessage.id == message_id,
        RoomMessage.author_user_id == actor.user_id,
        RoomMessage.org_id == actor.org_id,
        RoomMessage.tenant_id == actor.tenant_id,
    )
    room_id = await db.scalar(source.with_only_columns(RoomMessage.room_id))
    if room_id is None:
        raise room_not_found()
    await lock_room_command(db, actor, room_id)
    message = await db.scalar(source.execution_options(populate_existing=True))
    if message is None or message.member_period_id is None:
        raise room_not_found()
    frozen = sorted(str(target) for target in targets)
    if sorted(message.target_agent_ids) != frozen:
        raise ConflictError("ROOM_WORK_TARGETS_CHANGED", "같은 요청의 담당자를 바꿀 수 없습니다.")
    vetted = [await _target(db, actor, room_id, target, authz=authz) for target in targets]
    # The signed message carries the author's period; validate it after current write access.
    await require_admitted_room_message(db, message, actor=actor, agent_ids=targets, authz=authz)
    existing = await db.scalar(select(RoomRequest).where(RoomRequest.message_id == message_id))
    if existing is not None:
        return existing
    if message.current_version not in {None, 1}:
        raise _changed()

    request = await create_room_request(
        db, actor, message, message.member_period_id, automation=automation
    )
    await check_assignment_budget(db, request, additional=len(targets))
    for invitation, agent in vetted:
        task = RoomTask(
            id=uuid5(request.id, f"target:{agent.id}"),
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=room_id,
            request_id=request.id,
            initial_room_agent_id=invitation.id,
        )
        db.add(task)
        await db.flush()
        assignment = await _new_attempt(
            db,
            actor,
            request,
            task,
            invitation,
            agent,
            authz=authz,
            attempt_no=1,
            input_version=request.input_version,
        )
        if len(targets) == 1:
            await dispatch_room_assignment(db, assignment.id, authz=authz)
    return request


async def dispatch_room_assignment(
    db: AsyncSession, assignment_id: UUID, *, authz: AuthzService | None = None
) -> RoomDelivery:
    """Reauthorize one frozen target; a busy slot leaves the original delivery pending."""
    from app.services.room_assignment_inbox import deliver_room_input
    from app.services.room_work_lifecycle import fail_unlaunched_work

    request = await db.scalar(
        select(RoomRequest)
        .join(RoomAssignment, RoomAssignment.request_id == RoomRequest.id)
        .where(RoomAssignment.id == assignment_id)
    )
    if request is None:
        raise room_not_found()
    actor = await _request_actor(db, request)
    await lock_room_command(db, actor, request.room_id)
    assignment = await db.get_one(RoomAssignment, assignment_id, populate_existing=True)
    delivery = await db.get_one(
        RoomDelivery, uuid5(assignment_id, "initial"), populate_existing=True
    )
    if not assignment.is_current or delivery.status in {"failed", "canceled"}:
        return delivery
    invitation, agent = await _target(
        db,
        actor,
        request.room_id,
        assignment.agent_id,
        member_period_id=request.member_period_id,
        authz=authz,
    )
    if assignment.status != "queued" or assignment.wait_reason != "turn":
        return delivery
    if invitation.id != assignment.room_agent_id or not await assignment_policy_current(
        db, assignment, agent, requester_user_id=actor.user_id
    ):
        await fail_unlaunched_work(db, assignment, "assignment_authority_changed", rejected=True)
        return delivery
    resume = assignment.queue_priority > 0
    try:
        await check_dispatch_budget(db, request, assignment_id=assignment.id)
    except RoomBudgetExceeded as error:
        assignment.outcome = error.reason
        if error.reason in DISPATCH_WAIT_BUDGET_REASONS:
            assignment.status = "waiting"
            assignment.wait_reason = "budget"
        else:
            await fail_unlaunched_work(db, assignment, error.reason)
        await db.flush()
        return delivery
    if not await claim_room_assignment_slot(db, assignment.id, context=actor):
        return delivery
    if resume:
        from app.services.room_work_resume import admit_room_resume

        if delivery.conversation_id is None:
            raise _changed()
        execution = await room_context_for_assignment(
            db, assignment.id, actor=actor, conversation_id=delivery.conversation_id, authz=authz
        )
        conversation = await db.get_one(Conversation, delivery.conversation_id)
        await admit_room_resume(
            db, execution, assignment_id=assignment.id, conversation=conversation
        )
    elif delivery.status == "pending":
        await deliver_room_input(db, delivery.id, actor=actor, authz=authz)
    return delivery


async def rotate_attempt(
    db: AsyncSession,
    *,
    task: RoomTask,
    previous: RoomAssignment | None,
    agent_id: UUID,
    force_new_conversation: bool = False,
    authz: AuthzService | None = None,
) -> RoomAssignment:
    """Open the next attempt after a requester-authorized command resolves the previous one."""
    request = await db.get_one(RoomRequest, task.request_id)
    actor = await _request_actor(db, request)
    await lock_room_command(db, actor, request.room_id)
    latest = await db.scalar(
        select(RoomAssignment)
        .where(RoomAssignment.task_id == task.id)
        .order_by(RoomAssignment.attempt_no.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if latest is None:
        if previous is not None or task.initial_room_agent_id is not None:
            raise _changed()
    elif (
        previous is None
        or previous.id != latest.id
        or not latest.is_current
        or latest.status not in {"completed", "failed", "canceled", "rejected"}
    ):
        raise _changed()
    attempt_no = latest.attempt_no + 1 if latest is not None else 1
    authorized = await db.scalar(
        authorizing_command_query(
            org_id=request.org_id,
            tenant_id=request.tenant_id,
            room_id=request.room_id,
            request_id=request.id,
            task_id=task.id,
            requester_id=actor.user_id,
            agent_id=agent_id,
            previous_id=latest.id if latest is not None else None,
            result_id=uuid5(task.id, f"attempt:{attempt_no}"),
        )
    )
    if authorized is None:
        raise _changed()
    # Consent fixes the revision before a running predecessor stops. Legacy,
    # already accepted commands inherit the previous attempt's input.
    inherited_version = latest.input_version if latest is not None else request.input_version
    proposed_version = authorized.snapshot.get("input_version")
    input_version = None if "handoff" in authorized.snapshot else inherited_version
    if proposed_version is not None:
        if (
            type(proposed_version) is not int
            or proposed_version < 1
            or authorized.operation != "retry"
            or authorized.snapshot.get("input_message_id") != str(request.message_id)
        ):
            raise _changed()
        input_version = proposed_version
    pinned_message = str(request.message_id) if input_version is not None else None
    if (
        authorized.snapshot.get("effective_input_version", input_version) != input_version
        or authorized.snapshot.get("effective_input_message_id", pinned_message) != pinned_message
    ):
        raise _changed()
    invitation, agent = await _target(
        db,
        actor,
        request.room_id,
        agent_id,
        member_period_id=request.member_period_id,
        authz=authz,
    )
    await check_assignment_budget(db, request, additional=1)
    supplement_id = await rotation_supplement(db, authorized, request, task, latest)
    if latest is not None:
        latest.is_current = False
        await db.flush()
    assignment = await _new_attempt(
        db,
        actor,
        request,
        task,
        invitation,
        agent,
        authz=authz,
        attempt_no=attempt_no,
        input_version=input_version,
        supplement_id=supplement_id,
        force_new_conversation=force_new_conversation,
    )
    await dispatch_room_assignment(db, assignment.id, authz=authz)
    return assignment
