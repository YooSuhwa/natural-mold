"""Freeze the maximum audience of a Room assignment and each physical turn."""

from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AGENT_IDENTITY_FIXED
from app.authz.org_context import OrgContext
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_message_source import read_execution_text
from app.guardrails.pinning import admission_policy_for_run
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation_run import ConversationRun
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun


async def _fixed_agent_tree(db: AsyncSession, assignment: RoomAssignment) -> bool:
    """Resolve every configured active descendant in the same company and organization."""
    tree = (
        select(Agent.id.label("agent_id"))
        .where(Agent.id == assignment.agent_id)
        .cte(recursive=True)
    )
    links = AgentSubAgentLink
    tree = tree.union(
        select(links.sub_agent_id)
        .join(tree, tree.c.agent_id == links.parent_agent_id)
        .where(links.link_status == "active")
    )
    # A missing or unresolvable member of the tree counts against publication.
    total, eligible = (
        await db.execute(
            select(func.count(tree.c.agent_id), func.count(Agent.id)).select_from(
                tree.outerjoin(
                    Agent,
                    and_(
                        Agent.id == tree.c.agent_id,
                        Agent.tenant_id == assignment.tenant_id,
                        Agent.org_id == assignment.org_id,
                        Agent.archived_at.is_(None),
                        Agent.identity_mode == AGENT_IDENTITY_FIXED,
                    ),
                )
            )
        )
    ).one()
    return total > 0 and eligible == total


def _assignment_supplements(assignment: RoomAssignment) -> Select[tuple[UUID]]:
    # A supplemental instruction is requester-only, regardless of its text or detector result.
    return select(RoomSupplement.id).where(
        RoomSupplement.tenant_id == assignment.tenant_id,
        RoomSupplement.org_id == assignment.org_id,
        RoomSupplement.room_id == assignment.room_id,
        RoomSupplement.request_id == assignment.request_id,
        RoomSupplement.task_id == assignment.task_id,
        RoomSupplement.assignment_id == assignment.id,
    )


async def _private_model_input(db: AsyncSession, assignment: RoomAssignment, run_id: UUID) -> bool:
    # A running steer can arrive after claim. An instruction accepted during an
    # interrupt belongs to the specific resumed child, never to the interrupted parent.
    supplement = RoomSupplement
    affected = _assignment_supplements(assignment).where(
        or_(
            and_(supplement.placement == "running", supplement.source_run_id == run_id),
            and_(supplement.placement == "held", supplement.delivery_run_id == run_id),
            supplement.dispatched_run_id == run_id,
        )
    )
    return bool(await db.scalar(select(affected.exists())))


async def _plan_input_version(
    db: AsyncSession, assignment: RoomAssignment, request: RoomRequest
) -> int | None:
    """A planned handoff may use only the preceding steps' published result versions."""
    from app.authz.conversation_agent_checks import current_authz
    from app.schemas.room_collaboration import RoomCollaborationPlan
    from app.schemas.room_handoff import RoomHandoff
    from app.services.room_collaboration import checked_step
    from app.services.room_handoffs import handoff_command
    from app.services.room_result_projection import resolve_public_result_reply

    if assignment.input_version is not None:
        return (
            assignment.input_version if assignment.input_message_id == request.message_id else None
        )
    if request.plan_state is None or assignment.input_message_id is not None:
        return None
    receipt = await handoff_command(db, assignment)
    if receipt is None or receipt.snapshot.get("plan_step") is None:
        return None
    checked_step(request, receipt)
    verdict = request.routing_verdict or {}
    plan = RoomCollaborationPlan.model_validate(verdict.get("plan"))
    index = receipt.snapshot["plan_step"]
    if type(index) is not int or index < len(plan.parallel):
        return None
    attempts = verdict["plan_run"]["attempts"]
    expected = attempts[:index] if index == len(plan.parallel) else attempts[index - 1 : index]
    handoff = RoomHandoff.model_validate(receipt.snapshot["handoff"])
    refs = (handoff, *handoff.materials)
    if len(expected) != len(refs) or expected[0] != str(receipt.expected_assignment_id):
        return None
    from app.models.room_result import RoomAssignmentResult

    actor = OrgContext(
        tenant_id=request.tenant_id, org_id=request.org_id, user_id=request.requester_user_id
    )
    for ref, earlier in zip(refs, expected, strict=True):
        # Verify the backward edge before entering the recursive visibility projection.
        record = await db.get(RoomAssignmentResult, ref.result_id)
        if record is None or (record.request_id, str(record.assignment_id), record.version) != (
            request.id,
            earlier,
            ref.version,
        ):
            return None
        view = await resolve_public_result_reply(
            db, actor, request.room_id, ref.result_id, authz=current_authz()
        )
        if view is None or view.audience != "room" or view.status != "published":
            return None
    return request.input_version


async def _public_input_policy(
    db: AsyncSession, assignment: RoomAssignment, request: RoomRequest
) -> str | None:
    if (
        assignment.supplement_id is not None
        or assignment.identity_mode != AGENT_IDENTITY_FIXED
        or (
            assignment.request_id,
            assignment.room_id,
            assignment.org_id,
            assignment.tenant_id,
        )
        != (request.id, request.room_id, request.org_id, request.tenant_id)
    ):
        return None
    # A queued instruction enters the immutable initial delivery for this attempt.
    # In contrast a next_attempt record on its predecessor only affects its consumer above.
    queued = _assignment_supplements(assignment).where(RoomSupplement.placement == "queued")
    if await db.scalar(select(queued.exists())):
        return None
    message = await db.scalar(
        select(RoomMessage).where(
            RoomMessage.id == request.message_id,
            RoomMessage.tenant_id == request.tenant_id,
            RoomMessage.org_id == request.org_id,
            RoomMessage.room_id == request.room_id,
            RoomMessage.author_user_id == request.requester_user_id,
            RoomMessage.member_period_id == request.member_period_id,
        )
    )
    if message is None:
        return None
    version = await _plan_input_version(db, assignment, request)
    if version is None:
        return None
    source = await read_execution_text(db, message, version)
    if not source.product or not source.policy_semantic_digest:
        return None
    from app.services.room_file_materials import (
        result_file_format_for_row,
        room_result_sources_public,
    )

    # S17 requires the requester to inspect the generated file before its bytes or
    # identical final assistant text may leave the private preview.
    if await result_file_format_for_row(db, assignment=assignment) is not None:
        return None

    actor = OrgContext(
        tenant_id=request.tenant_id, org_id=request.org_id, user_id=request.requester_user_id
    )
    if not await room_result_sources_public(
        db,
        actor,
        room_id=assignment.room_id,
        message_id=message.id,
        message_version=version,
        instruction_version_id=assignment.instruction_version_id,
    ):
        return None
    if not await _fixed_agent_tree(db, assignment):
        return None
    return source.policy_semantic_digest


async def assignment_output_eligible(
    db: AsyncSession, assignment: RoomAssignment, request: RoomRequest
) -> bool:
    return await _public_input_policy(db, assignment, request) is not None


async def physical_output_eligible(
    db: AsyncSession,
    assignment: RoomAssignment,
    request: RoomRequest,
    run: ConversationRun,
    *,
    before_number: int | None = None,
) -> bool:
    # Every Room resume consumes a requester-only question answer or tool approval.
    # The durable resume intent is linked later in the admission transaction.
    if (
        not assignment.room_output_public_eligible
        or run.source != "chat"
        or run.parent_run_id is not None
        or await _private_model_input(db, assignment, run.id)
    ):
        return False
    pin = admission_policy_for_run(run.metadata_json, assignment.tenant_id)
    if pin is None or pin.surface != "room_text":
        return False
    semantics = await _public_input_policy(db, assignment, request)
    if semantics is None or semantics != room_policy_semantic_digest(pin):
        return False
    # Any inherited private or unaccounted physical turn may have contributed to the
    # checkpoint used by this model. A later fixed assignee cannot widen that audience.
    physical = RoomAssignmentRun
    if request.run_count:
        retained = await db.scalar(
            select(func.count()).select_from(physical).where(physical.request_id == request.id)
        )
        if retained != request.run_count:
            return False
    bound = select(physical.id).where(
        physical.conversation_id == run.conversation_id,
        physical.run_id == ConversationRun.id,
        physical.binding_id == assignment.binding_id,
    )
    stray = select(ConversationRun.id).where(
        ConversationRun.conversation_id == run.conversation_id,
        ConversationRun.id != run.id,
        ConversationRun.created_at <= run.created_at,
        ~bound.exists(),
    )
    if await db.scalar(select(stray.exists())):
        return False
    history = (
        select(
            physical.run_id,
            physical.parent_run_id,
            physical.room_output_public_eligible,
            RoomAssignment,
        )
        .join(RoomAssignment, RoomAssignment.id == physical.assignment_id)
        .where(physical.conversation_id == run.conversation_id, physical.run_id != run.id)
    )
    if before_number is not None:
        history = history.where(physical.request_run_number < before_number)
    for previous_id, parent_id, eligible, predecessor in await db.execute(history):
        if (
            not eligible
            or parent_id is not None
            or await _private_model_input(db, predecessor, previous_id)
            or await _public_input_policy(db, predecessor, request) != semantics
        ):
            return False
    return True


async def latest_room_result_run(
    db: AsyncSession, assignment: RoomAssignment, run_id: UUID
) -> bool:
    """A delayed physical completion on the same attempt is only a historical preview."""
    physical = RoomAssignmentRun
    latest = await db.scalar(
        select(physical.run_id)
        .where(
            physical.assignment_id == assignment.id,
            physical.room_id == assignment.room_id,
            physical.request_id == assignment.request_id,
            physical.tenant_id == assignment.tenant_id,
            physical.org_id == assignment.org_id,
        )
        .order_by(physical.request_run_number.desc())
        .limit(1)
    )
    return latest == run_id


async def current_room_result_is_public(
    db: AsyncSession, *, assignment: RoomAssignment, physical: RoomAssignmentRun
) -> bool:
    if not physical.room_output_public_eligible or (
        physical.assignment_id,
        physical.request_id,
        physical.room_id,
        physical.binding_id,
        physical.tenant_id,
        physical.org_id,
    ) != (
        assignment.id,
        assignment.request_id,
        assignment.room_id,
        assignment.binding_id,
        assignment.tenant_id,
        assignment.org_id,
    ):
        return False
    request = await db.get(RoomRequest, assignment.request_id)
    run = await db.scalar(
        select(ConversationRun).where(
            ConversationRun.id == physical.run_id,
            ConversationRun.conversation_id == physical.conversation_id,
            ConversationRun.agent_id == assignment.agent_id,
            ConversationRun.tenant_id == assignment.tenant_id,
            ConversationRun.org_id == assignment.org_id,
        )
    )
    if request is None or run is None or run.user_id != request.requester_user_id:
        return False
    return await physical_output_eligible(
        db, assignment, request, run, before_number=physical.request_run_number
    )
