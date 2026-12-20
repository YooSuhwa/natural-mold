"""A user's own spend broken down by agent / model (F-14, plan 8.7 Q8, 9.6).

New receipts retain the model actually billed. Linked terminal token rows
are summaries and must not be added to those receipts. Older and unlinked
usage keeps the legacy read path. Both sources enforce the caller, organization
and visible agent boundary before aggregation.
"""

from __future__ import annotations

import uuid
from datetime import date as date_type
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Row, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Subquery

from app.authz.moldy_scope import unmanaged_agent
from app.authz.org_context import OrgContext
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.tenancy.context import TenantContext

Axis = Literal["agent", "model"]


def _calls(
    user_id: uuid.UUID | None,
    *,
    authorized_agent: uuid.UUID | None = None,
    axis: Axis = "agent",
    context: OrgContext | TenantContext | None = None,
    from_date: date_type | None = None,
    to_date: date_type | None = None,
) -> Subquery:
    if user_id is None and authorized_agent is None:
        raise ValueError("usage requires a caller or an authorized agent")
    e, u = SpendEvent, TokenUsage
    billed = select(
        e.spent_on.label("day"),
        e.agent_id,
        e.model_id,
        e.tokens_in,
        e.tokens_out,
        e.cost_usd,
        e.request_count,
    ).where(e.spent_on.is_not(None), e.settled_at.is_not(None))
    linked = select(e.event_id).where(e.usage_id == u.id, e.tenant_id == u.tenant_id).exists()
    legacy = (
        select(
            func.date(u.created_at),
            u.agent_id,
            Agent.model_id,
            u.prompt_tokens,
            u.completion_tokens,
            u.estimated_cost,
            literal(1),
        )
        .join(Agent, Agent.id == u.agent_id)
        .where(~linked)
    )
    if user_id is not None:
        billed = billed.where(e.user_id == user_id)
        legacy = legacy.where(u.caller_user_id == user_id)
    if authorized_agent is not None:
        billed = billed.where(e.agent_id == authorized_agent)
        legacy = legacy.where(u.agent_id == authorized_agent)
    if isinstance(context, OrgContext):
        billed = billed.where(e.org_id == context.org_id, e.tenant_id == context.tenant_id)
        legacy = legacy.where(u.org_id == context.org_id, u.tenant_id == context.tenant_id)
    elif context is not None:
        billed = billed.where(e.tenant_id == context.tenant_id)
        legacy = legacy.where(
            (u.tenant_id == context.tenant_id) | (u.tenant_id.is_(None) & u.org_id.is_(None))
        )
    if from_date is not None and to_date is not None:
        billed = billed.where(e.spent_on.between(from_date, to_date))
        legacy = legacy.where(
            u.created_at >= datetime.combine(from_date, time.min),
            u.created_at < datetime.combine(to_date + timedelta(days=1), time.min),
        )
    calls = union_all(billed, legacy).subquery()
    if authorized_agent is not None:
        return calls
    named = (
        select(calls, Agent.name.label("agent_name"))
        .join(Agent, Agent.id == calls.c.agent_id)
        .where(Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD)
    )
    if context is not None:
        named = named.where(Agent.tenant_id == context.tenant_id)
    if axis == "agent":
        named = named.where(unmanaged_agent())
    return named.subquery()


def agent_calls(
    agent_id: uuid.UUID,
    caller_user_id: uuid.UUID | None,
    *,
    from_date: date_type | None = None,
    to_date: date_type | None = None,
) -> Subquery:
    """The agent usage gate grants either the full agent or just the caller's share."""
    return _calls(caller_user_id, authorized_agent=agent_id, from_date=from_date, to_date=to_date)


async def own_usage_by_agent(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    context: TenantContext | None = None,
    from_date: date_type | None = None,
    to_date: date_type | None = None,
) -> list[dict[str, Any]]:
    calls = _calls(user_id, context=context, from_date=from_date, to_date=to_date).c
    query = select(
        calls.agent_id,
        calls.agent_name,
        func.coalesce(func.sum(calls.tokens_in + calls.tokens_out), 0).label("total_tokens"),
        func.coalesce(func.sum(calls.cost_usd), Decimal("0")).label("cost"),
    ).group_by(calls.agent_id, calls.agent_name)
    return [
        {
            "agent_id": str(row.agent_id),
            "agent_name": row.agent_name,
            "total_tokens": row.total_tokens,
            "estimated_cost": float(row.cost),
        }
        for row in (await db.execute(query)).all()
    ]


async def own_daily_rows(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    axis: Axis,
    target_id: uuid.UUID | None,
    from_date: date_type,
    to_date: date_type,
    by_target: bool,
    context: OrgContext | TenantContext | None = None,
) -> list[Row[Any]]:
    """``/usage/daily`` agent/model axes: rows labelled like the aggregate tables'."""
    calls = _calls(user_id, context=context, axis=axis, from_date=from_date, to_date=to_date).c
    day = calls.day
    target = calls.agent_id if axis == "agent" else calls.model_id
    columns: list[Any] = [
        day.label("date"),
        func.sum(calls.tokens_in).label("total_tokens_in"),
        func.sum(calls.tokens_out).label("total_tokens_out"),
        func.sum(calls.cost_usd).label("total_cost_usd"),
        func.sum(calls.request_count).label("request_count"),
    ]
    groups: list[Any] = [day]
    if by_target:
        columns.append(target.label("target_id"))
        groups.append(target)
    query = select(*columns)
    if target_id is not None:
        query = query.where(target == target_id)
    query = query.group_by(*groups).order_by(*(group.asc() for group in groups))
    return list((await db.execute(query)).all())


__all__ = ["agent_calls", "own_daily_rows", "own_usage_by_agent"]
