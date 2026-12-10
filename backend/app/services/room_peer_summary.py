"""Project just the send and receipt of a Room peer question, scoped to its parent."""

from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.tool_modes import DELEGATION, ToolApprovalPlan
from app.authz.org_context import OrgContext
from app.authz.room_execution_actor import load_room_work_actor
from app.exceptions import AppError
from app.guardrails.policy import tool_risk_from_settings
from app.models.organization import Tenant
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.room_timeline import RoomPeerExchange
from app.services.room_peer_transcript import peer_transcript
from app.services.room_result_grade import current_room_result_is_public
from app.services.room_timeline_scope import RoomTimelineScope
from app.services.room_work import assignment_policy_current, room_agent_runtime_policy
from app.tools.keys import agent_ref


async def public_peer_origin(db: AsyncSession, parent: RoomAssignment, run_id: UUID) -> bool:
    if parent.identity_mode != "fixed" or not parent.room_output_public_eligible:
        return False
    physical = await db.scalar(
        select(RoomAssignmentRun).where(
            RoomAssignmentRun.run_id == run_id,
            RoomAssignmentRun.assignment_id == parent.id,
            RoomAssignmentRun.room_id == parent.room_id,
        )
    )
    return physical is not None and await current_room_result_is_public(
        db, assignment=parent, physical=physical
    )


async def peer_exchanges(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    parent: RoomAssignment,
    request: RoomRequest,
) -> list[RoomPeerExchange]:
    scope.require_actor(actor)
    requester = (actor.user_id, scope.period_id) == (
        request.requester_user_id,
        request.member_period_id,
    )
    query = (
        select(
            RoomPeerDelegation.id,
            RoomPeerDelegation.target_agent_id,
            RoomPeerDelegation.target_roster_id,
            RoomPeerDelegation.status,
            RoomPeerDelegation.public_summary,
            RoomPeerDelegation.parent_run_id,
            RoomPeerDelegation.child_assignment_id,
            RoomPeerDelegation.created_at,
            RoomQuestionWait.decided_at,
        )
        .outerjoin(RoomQuestionWait, RoomQuestionWait.id == RoomPeerDelegation.id)
        .where(
            RoomPeerDelegation.parent_assignment_id == parent.id,
            RoomPeerDelegation.parent_task_id == parent.task_id,
            RoomPeerDelegation.request_id == request.id,
            RoomPeerDelegation.room_id == scope.room_id,
            RoomPeerDelegation.tenant_id == actor.tenant_id,
            RoomPeerDelegation.org_id == actor.org_id,
            RoomPeerDelegation.status.in_(
                ("accepted", "waiting", "replied", "delivered", "closed")
            ),
        )
        .order_by(RoomPeerDelegation.created_at, RoomPeerDelegation.id)
    )
    if not requester:
        query = query.where(RoomPeerDelegation.public_summary.is_(True))
    rows = (await db.execute(query)).all()
    sender = scope.directory.get("agent", parent.agent_id)
    if not rows or sender is None or not sender.can_request:
        return []
    owner = OrgContext(
        user_id=request.requester_user_id, tenant_id=actor.tenant_id, org_id=actor.org_id
    )
    try:
        source = await load_room_work_actor(db, owner, scope.room_id, parent.agent_id, scope.authz)
        if (
            source.period.id != request.member_period_id
            or source.roster.id != parent.room_agent_id
            or not await assignment_policy_current(
                db, parent, source.agent, requester_user_id=owner.user_id
            )
        ):
            return []
    except AppError as error:
        if error.status in (403, 404):
            return []
        raise
    runtime = await room_agent_runtime_policy(
        db, source.agent, tenant_id=actor.tenant_id, org_id=actor.org_id
    )
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == actor.tenant_id))
    result = []
    for ident, target_id, roster_id, status, public, run_id, child_id, asked_at, decided_at in rows:
        entry = scope.directory.get("agent", target_id)
        if entry is None or not entry.can_request:
            continue
        try:
            target = await load_room_work_actor(db, owner, scope.room_id, target_id, scope.authz)
        except AppError as error:
            if error.status in (403, 404):
                continue
            raise
        if target.roster.id != roster_id or target.period.id != request.member_period_id:
            continue
        ref = agent_ref(target_id, target.agent.name)
        company = await tool_risk_from_settings(
            db, actor.tenant_id, settings, resource_key=(DELEGATION.key, ref.key)
        )
        plan = ToolApprovalPlan("chat", settings=runtime.effective.tool_approval, company=company)
        mode = plan.decide_child(ref).kind
        if mode == "hidden" or (
            company and (company.switched_off(DELEGATION) or company.switched_off(ref))
        ):
            continue
        if not requester and (
            not public
            or mode != "auto"
            or target.agent.identity_mode != "fixed"
            or not await public_peer_origin(db, parent, run_id)
        ):
            continue
        detail_id = None
        if requester and child_id is not None:
            from app.services.room_timeline_work_scope import assignment_detail_authority

            child = await db.get(RoomAssignment, child_id)
            if (
                child is not None
                and child.request_id == request.id
                and child.room_id == scope.room_id
            ):
                try:
                    await assignment_detail_authority(
                        db, actor, child, request, scope.period_id, scope.authz
                    )
                    detail_id = child.id
                except AppError as error:
                    if error.status not in (403, 404):
                        raise
        question = reply = None
        detail_surface = scope.thread_id is not None or scope.assignment_id == parent.id
        if detail_surface or status == "closed":
            question, reply = await peer_transcript(
                db, actor, owner, scope, parent, request, ident, requester=requester
            )
        if status == "closed" and reply is None:
            continue
        result.append(
            RoomPeerExchange(
                id=uuid5(NAMESPACE_URL, f"moldy-room-peer-summary:{ident}"),
                recipient=scope.directory.author("agent", target_id),
                detail_assignment_id=detail_id,
                asked_at=asked_at,
                replied_at=decided_at if status == "delivered" else None,
                replied=status == "delivered",
                late=status == "closed",
                question=question if detail_surface else None,
                reply=reply if detail_surface else None,
            )
        )
    return result
