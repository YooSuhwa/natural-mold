"""Measured USD and incomplete accounting for a room or one of its root requests."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import org_scoped, private_scope_predicate
from app.models.conversation_run import RUN_ACTIVE_STATUSES, ConversationRun
from app.models.conversation_run_metrics import ConversationRunMetrics
from app.models.execution_contract import Attempt, ChargeLink
from app.models.image_description_charge import ImageDescriptionCharge
from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.token_usage import TokenUsage


@dataclass(frozen=True, slots=True)
class RoomSpend:
    priced_usd: Decimal
    unpriced_count: int
    pending_count: int
    total_tokens: int


async def room_spend(
    db: AsyncSession,
    *,
    room_id: UUID,
    request_id: UUID | None = None,
    viewer: OrgContext | None = None,
    exclude_pending_run_id: UUID | None = None,
    conversation_id: UUID | None = None,
) -> RoomSpend:
    """Sum each posting once, including auxiliary calls sharing a physical run.

    Callers enforcing a cap hold the room/request admission locks. A running model's
    own pre-call guard can exclude that run's pending primary posting. Its auxiliary
    calls and any measured charges still count.
    """
    posted = select(
        TokenUsage.estimated_cost.label("cost"),
        TokenUsage.total_tokens.label("tokens"),
        case(
            (
                or_(
                    TokenUsage.estimated_cost.is_(None),
                    ConversationRunMetrics.usage_complete.is_(False),
                ),
                1,
            ),
            else_=0,
        ).label("unpriced"),
        literal(0).label("pending"),
    ).outerjoin(ConversationRunMetrics, ConversationRunMetrics.run_id == TokenUsage.run_id)
    posted = posted.where(TokenUsage.room_id == room_id)
    physical = RoomAssignmentRun
    active = ConversationRun.status.in_(RUN_ACTIVE_STATUSES)
    missing_primary = TokenUsage.id.is_(None)
    pending_primary = missing_primary & active
    if exclude_pending_run_id is not None:
        pending_primary = pending_primary & (physical.run_id != exclude_pending_run_id)
    unposted = (
        select(
            literal(None),
            literal(0),
            physical.unmeasured_aux_calls + case((missing_primary & ~active, 1), else_=0),
            case((pending_primary, 1), else_=0),
        )
        .select_from(physical)
        .join(ConversationRun, ConversationRun.id == physical.run_id)
        .outerjoin(TokenUsage, TokenUsage.run_id == physical.run_id)
        .where(physical.room_id == room_id)
    )
    auxiliary_pending = (
        select(literal(None), literal(0), literal(0), literal(1))
        .select_from(physical)
        .join(ConversationRun, ConversationRun.id == physical.run_id)
        .join(ImageDescriptionCharge, ImageDescriptionCharge.run_id == physical.run_id)
        .where(physical.room_id == room_id, ImageDescriptionCharge.settlement_digest.is_not(None))
    )
    router_open = select(
        literal(None),
        literal(0),
        case((RoomRouterCall.status == "unmeasured", 1), else_=0),
        case((RoomRouterCall.status == "pending", 1), else_=0),
    ).where(RoomRouterCall.room_id == room_id, RoomRouterCall.status != "settled")
    router_posted = (
        select(
            ChargeLink.amount * ChargeLink.direction,
            case(
                (
                    ChargeLink.correction_of.is_(None),
                    func.coalesce(Attempt.tokens_in, 0) + func.coalesce(Attempt.tokens_out, 0),
                ),
                else_=0,
            ),
            case(
                (
                    ((Attempt.cost_source == "unknown") | ChargeLink.charge_id.is_(None))
                    & (RoomRouterCall.status == "settled")
                    & ChargeLink.correction_of.is_(None),
                    1,
                ),
                else_=0,
            ),
            literal(0),
        )
        .select_from(RoomRouterCall)
        .join(
            Attempt,
            (Attempt.request_id == RoomRouterCall.id)
            & (Attempt.tenant_id == RoomRouterCall.tenant_id)
            & (Attempt.org_id == RoomRouterCall.org_id)
            & (Attempt.purpose == "room_router"),
        )
        .outerjoin(
            ChargeLink,
            (ChargeLink.attempt_id == Attempt.attempt_id)
            & (ChargeLink.tenant_id == RoomRouterCall.tenant_id)
            & (ChargeLink.org_id == RoomRouterCall.org_id),
        )
        .where(RoomRouterCall.room_id == room_id)
    )
    retained = select(
        RoomRequest.retained_priced_usd,
        RoomRequest.retained_tokens,
        RoomRequest.retained_unpriced_count,
        RoomRequest.retained_pending_count,
    ).where(RoomRequest.room_id == room_id)
    if request_id is not None:
        posted = posted.where(TokenUsage.room_request_id == request_id)
        unposted = unposted.where(physical.request_id == request_id)
        auxiliary_pending = auxiliary_pending.where(physical.request_id == request_id)
        router_open = router_open.where(RoomRouterCall.request_id == request_id)
        router_posted = router_posted.where(RoomRouterCall.request_id == request_id)
        retained = retained.where(RoomRequest.id == request_id)
    if viewer is not None:
        private_runs = private_scope_predicate(ConversationRun, viewer)
        posted = org_scoped(posted, TokenUsage, viewer).where(
            TokenUsage.caller_user_id == viewer.user_id
        )
        unposted = unposted.where(private_runs)
        auxiliary_pending = auxiliary_pending.where(private_runs)
        router_open = org_scoped(router_open, RoomRouterCall, viewer).where(
            RoomRouterCall.requester_user_id == viewer.user_id
        )
        router_posted = org_scoped(router_posted, RoomRouterCall, viewer).where(
            RoomRouterCall.requester_user_id == viewer.user_id
        )
        retained = org_scoped(retained, RoomRequest, viewer).where(
            RoomRequest.requester_user_id == viewer.user_id
        )
    if conversation_id is None:
        events = union_all(
            posted, unposted, auxiliary_pending, router_open, router_posted, retained
        ).subquery()
    else:
        events = union_all(
            posted.where(TokenUsage.conversation_id == conversation_id),
            unposted.where(physical.conversation_id == conversation_id),
            auxiliary_pending.where(physical.conversation_id == conversation_id),
        ).subquery()
    cost, tokens, unpriced, pending = (
        await db.execute(
            select(
                func.sum(events.c.cost),
                func.sum(events.c.tokens),
                func.sum(events.c.unpriced),
                func.sum(events.c.pending),
            )
        )
    ).one()
    return RoomSpend(
        priced_usd=cost or Decimal(0),
        total_tokens=int(tokens or 0),
        unpriced_count=int(unpriced or 0),
        pending_count=int(pending or 0),
    )
