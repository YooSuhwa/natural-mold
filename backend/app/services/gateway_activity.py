"""What an organization's model sends and tools did, from Moldy's own tables.

Money comes from ``spend_events``, which the ledger settles, and states from
``execution_attempts`` and the tool receipts. Langfuse is never asked: it samples, it may be off
and it does not know what was booked. The caller has already checked ``can_view_usage``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Date, and_, case, func, literal, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.models.approval_grant import ApprovalGrant
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.execution_contract import Attempt, ExecutionRequest
from app.models.model import Model
from app.models.organization import Organization
from app.models.spend_event import SpendEvent
from app.schemas.org_usage import OrgApprovalUsage, OrgToolUsage

type GroupBy = Literal["purpose", "model", "day"]
UNLISTED: Final = ("private_chat", "room_router")
MAX_ROWS: Final = 100


class CallGroup(BaseModel):
    key: str
    calls: int = 0
    sends: int = 0
    failed_sends: int = 0
    unknown_cost_calls: int = 0
    cost_usd: Decimal = Decimal(0)
    estimated_cost_usd: Decimal = Decimal(0)
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    latency_p50_ms: int | None = None
    latency_p95_ms: int | None = None
    first_token_p50_ms: int | None = None


class AttemptRow(BaseModel):
    attempt_id: UUID
    call_id: UUID
    attempt_no: int
    started_at: datetime
    purpose: str
    model: str | None
    transport: str | None
    outcome: str | None
    error_kind: str | None
    http_status: int | None
    provider_request_id: str | None
    first_token_ms: int | None
    latency_ms: int | None
    tokens_in: int | None
    tokens_out: int | None
    cost_source: str | None
    run_id: UUID | None


class AttemptPage(BaseModel):
    items: list[AttemptRow]
    next_cursor: str | None = None


def _visible_models(org_id: UUID) -> Any:
    company = select(Organization.tenant_id).where(Organization.id == org_id).scalar_subquery()
    return Model.tenant_id.is_(None) | (Model.tenant_id == company)


def _window(column: Any, first: date, last: date) -> Any:
    since = datetime.combine(first, time(), UTC)
    return and_(column >= since, column < datetime.combine(last + timedelta(days=1), time(), UTC))


def _percentile(db: AsyncSession, part: float, column: Any) -> Any:
    if db.get_bind().dialect.name == "sqlite":
        return func.json_group_array(column)
    return func.percentile_cont(part).within_group(column)


def _elapsed(db: AsyncSession, start: Any, end: Any) -> Any:
    if db.get_bind().dialect.name == "sqlite":
        return func.round((func.julianday(end) - func.julianday(start)) * 86400, 3)
    return func.extract("epoch", end - start)


def _whole(row: Mapping[Any, Any]) -> dict[str, Any]:
    values = dict(row)
    for name, value in row.items():
        if not name.endswith(("_ms", "_seconds")) or value is None:
            continue
        if isinstance(value, str):
            samples = sorted(v for v in json.loads(value) if v is not None)
            if not samples:
                values[name] = None
                continue
            index = (len(samples) - 1) * (0.95 if "p95" in name else 0.5)
            low = int(index)
            value = samples[low] + (samples[min(low + 1, len(samples) - 1)] - samples[low]) * (
                index - low
            )
        values[name] = round(value) if name.endswith("_ms") else round(value, 3)
    return values


async def call_groups(
    db: AsyncSession, org_id: UUID, first: date, last: date, group_by: GroupBy
) -> list[CallGroup]:
    """Sends and money are added up apart, since one call has many sends and one or more charges."""
    keys: dict[GroupBy, tuple[Any, Any]] = {
        "purpose": (Attempt.purpose, SpendEvent.purpose),
        "model": (Attempt.model_id, SpendEvent.model_id),
        "day": (
            (
                func.date(Attempt.started_at)
                if db.get_bind().dialect.name == "sqlite"
                else func.timezone("UTC", Attempt.started_at).cast(Date)
            ),
            SpendEvent.spent_on,
        ),
    }
    send_key, spend_key = keys[group_by]
    if group_by == "day" and db.get_bind().dialect.name == "sqlite":
        spend_key = func.date(SpendEvent.spent_on)
    failed = and_(Attempt.ended_at.is_not(None), Attempt.outcome == "failed")
    sends = await db.execute(
        select(
            send_key.label("key"),
            func.count(Attempt.effect_id.distinct()).label("calls"),
            func.count().label("sends"),
            func.count().filter(failed).label("failed_sends"),
            func.count(Attempt.effect_id.distinct())
            .filter(Attempt.cost_source == "unknown")
            .label("unknown_cost_calls"),
            func.coalesce(func.sum(Attempt.tokens_cached), 0).label("tokens_cached"),
            _percentile(db, 0.5, Attempt.latency_ms).label("latency_p50_ms"),
            _percentile(db, 0.95, Attempt.latency_ms).label("latency_p95_ms"),
            _percentile(db, 0.5, Attempt.first_token_ms).label("first_token_p50_ms"),
        )
        .where(
            Attempt.org_id == org_id,
            Attempt.purpose.not_in(UNLISTED),
            _window(Attempt.started_at, first, last),
        )
        .group_by(send_key)
    )
    estimated = case((SpendEvent.cost_source == "estimate", SpendEvent.cost_usd), else_=0)
    spends = await db.execute(
        select(
            spend_key.label("key"),
            func.coalesce(func.sum(SpendEvent.cost_usd), 0).label("cost_usd"),
            func.coalesce(func.sum(estimated), 0).label("estimated_cost_usd"),
            func.coalesce(func.sum(SpendEvent.tokens_in), 0).label("tokens_in"),
            func.coalesce(func.sum(SpendEvent.tokens_out), 0).label("tokens_out"),
        )
        .where(
            SpendEvent.org_id == org_id,
            SpendEvent.purpose.not_in(UNLISTED),
            SpendEvent.settled_at.is_not(None),
            SpendEvent.spent_on.between(first, last),
        )
        .group_by(spend_key)
    )
    merged: dict[Any, dict[str, Any]] = {}
    for row in (*sends.mappings(), *spends.mappings()):
        merged.setdefault(row["key"], {}).update(_whole(row))
    names: dict[Any, str] = {}
    if group_by == "model":
        found = await db.execute(
            select(Model.id, Model.display_name).where(
                Model.id.in_(merged), _visible_models(org_id)
            )
        )
        names = dict(found.tuples().all())
    groups = [
        CallGroup.model_validate(
            {
                **values,
                "key": names.get(key, "unlisted")
                if group_by == "model"
                else str(key or "unlisted"),
            }
        )
        for key, values in merged.items()
    ]
    if group_by == "day":
        return sorted(groups, key=lambda group: group.key, reverse=True)
    return sorted(groups, key=lambda group: (-group.cost_usd, group.key))


def _request_run_id(kind: str | None, source: str | None, origin: UUID | None) -> UUID | None:
    if kind == "llm_call":
        return origin
    if kind == "llm_run" and source:
        try:
            return UUID(source)
        except ValueError:
            return None
    return None


async def attempt_page(
    db: AsyncSession,
    org_id: UUID,
    first: date,
    last: date,
    *,
    outcome: str | None = None,
    error_kind: str | None = None,
    purpose: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> AttemptPage:
    limit = max(1, min(limit, MAX_ROWS))
    query = (
        select(
            Attempt,
            Model.display_name,
            ExecutionRequest.source_kind,
            ExecutionRequest.source_id,
            ExecutionRequest.origin_run_id,
        )
        .outerjoin(
            ExecutionRequest,
            and_(
                ExecutionRequest.request_id == Attempt.request_id,
                ExecutionRequest.tenant_id == Attempt.tenant_id,
                ExecutionRequest.org_id == Attempt.org_id,
            ),
        )
        .outerjoin(Model, and_(Model.id == Attempt.model_id, _visible_models(org_id)))
        .where(
            Attempt.org_id == org_id,
            Attempt.purpose.not_in(UNLISTED),
            _window(Attempt.started_at, first, last),
        )
        .order_by(Attempt.started_at.desc(), Attempt.attempt_id.desc())
        .limit(limit + 1)
    )
    if error_kind is not None:
        query = query.where(Attempt.error_kind == error_kind)
    if outcome is not None:
        query = query.where(Attempt.outcome == outcome)
    if purpose is not None:
        query = query.where(Attempt.purpose == purpose)
    if cursor is not None:
        at, _, last_id = cursor.partition("_")
        try:
            started_at = datetime.fromisoformat(at)
            if started_at.tzinfo is None:
                raise ValueError
            key = (started_at.astimezone(UTC), UUID(last_id))
        except (ValueError, OverflowError) as exc:
            raise AppError(
                "validation_error", "다음 페이지 위치가 올바르지 않습니다.", 422
            ) from exc
        query = query.where(
            tuple_(Attempt.started_at, Attempt.attempt_id)
            < tuple_(literal(key[0]), literal(key[1]))
        )
    rows = (await db.execute(query)).all()
    items = [
        AttemptRow(
            call_id=attempt.effect_id,
            model=name,
            run_id=attempt.run_id or _request_run_id(kind, source, origin),
            **{
                field: getattr(attempt, field)
                for field in AttemptRow.model_fields
                if field not in {"call_id", "model", "run_id"}
            },
        )
        for attempt, name, kind, source, origin in rows[:limit]
    ]
    more = len(rows) > limit
    end = items[-1] if more else None
    next_cursor = None
    if end:
        started = end.started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        next_cursor = f"{started.isoformat()}_{end.attempt_id}"
    return AttemptPage(items=items, next_cursor=next_cursor)


async def tool_groups(
    db: AsyncSession, org_id: UUID, first: date, last: date
) -> list[OrgToolUsage]:
    r = ConversationRunToolReceipt
    duration = _elapsed(db, r.created_at, r.updated_at) * 1000
    success = (r.outcome == "success") | (r.outcome.is_(None) & (r.status == "completed"))
    refused = (r.outcome == "refused") | (r.status == "auth_rejected")
    unknown = (r.outcome == "unknown") | (r.outcome.is_(None) & (r.status == "started"))
    rows = await db.execute(
        select(
            r.resource_key,
            r.tool_name.label("name"),
            func.count().label("calls"),
            func.count().filter(success).label("success"),
            func.count().filter(refused).label("refused"),
            func.count().filter(unknown).label("unknown"),
            _percentile(db, 0.5, case((r.status == "completed", duration))).label("p50_ms"),
        )
        .where(r.org_id == org_id, _window(r.created_at, first, last))
        .group_by(r.resource_key, r.tool_name)
        .order_by(func.count().desc(), r.tool_name, r.resource_key)
    )
    return [OrgToolUsage.model_validate(_whole(row)) for row in rows.mappings()]


async def approval_groups(
    db: AsyncSession, org_id: UUID, first: date, last: date
) -> list[OrgApprovalUsage]:
    a = ApprovalGrant
    approved = a.status.in_(("approved", "edited", "consumed"))
    rejected = a.status == "rejected"
    decision = case((approved | rejected, _elapsed(db, a.created_at, a.decided_at)))
    rows = await db.execute(
        select(
            a.risk_tier,
            func.count().label("asked"),
            func.count().filter(approved).label("approved"),
            func.count().filter(rejected).label("rejected"),
            func.count().filter(a.status == "expired").label("expired"),
            _percentile(db, 0.5, decision).label("p50_seconds"),
        )
        .where(a.org_id == org_id, _window(a.created_at, first, last))
        .group_by(a.risk_tier)
        .order_by(a.risk_tier)
    )
    return [OrgApprovalUsage.model_validate(_whole(row)) for row in rows.mappings()]
