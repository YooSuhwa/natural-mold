"""What an organization's model sends and tools did, from Moldy's own tables.

Money comes from ``spend_events``, which the ledger settles, and states from
``execution_attempts`` and the tool receipts. Langfuse is never asked: it samples, it may be off
and it does not know what was booked. The caller has already checked ``can_view_usage``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Date, and_, case, func, literal, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_run import ConversationRunToolReceipt
from app.models.execution_contract import Attempt
from app.models.model import Model
from app.models.spend_event import SpendEvent

type GroupBy = Literal["purpose", "model", "day"]
UNLISTED: Final = ("private_chat", "room_router")
MAX_ROWS: Final = 100


class CallGroup(BaseModel):
    key: str
    calls: int = 0
    sends: int = 0
    failed_sends: int = 0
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
    purpose: str | None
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


class ToolGroup(BaseModel):
    tool_name: str
    effect_kind: str
    calls: int
    completed: int
    auth_rejected: int
    unfinished: int
    duration_p95_ms: int | None


def _window(column: Any, first: date, last: date) -> Any:
    since = datetime.combine(first, time(), UTC)
    return and_(column >= since, column < datetime.combine(last + timedelta(days=1), time(), UTC))


def _percentile(part: float, column: Any) -> Any:
    return func.percentile_cont(part).within_group(column)


def _whole(row: Mapping[Any, Any]) -> dict[str, Any]:
    return {
        name: round(value) if name.endswith("_ms") and value is not None else value
        for name, value in row.items()
    }


async def call_groups(
    db: AsyncSession, org_id: UUID, first: date, last: date, group_by: GroupBy
) -> list[CallGroup]:
    """Sends and money are added up apart, since one call has many sends and one or more charges."""
    keys: dict[GroupBy, tuple[Any, Any]] = {
        "purpose": (Attempt.purpose, SpendEvent.purpose),
        "model": (Attempt.model_id, SpendEvent.model_id),
        "day": (
            func.timezone("UTC", Attempt.started_at).cast(Date),
            SpendEvent.spent_on,
        ),
    }
    send_key, spend_key = keys[group_by]
    failed = and_(Attempt.ended_at.is_not(None), Attempt.outcome == "failed")
    sends = await db.execute(
        select(
            send_key.label("key"),
            func.count(Attempt.effect_id.distinct()).label("calls"),
            func.count().label("sends"),
            func.count().filter(failed).label("failed_sends"),
            func.coalesce(func.sum(Attempt.tokens_cached), 0).label("tokens_cached"),
            _percentile(0.5, Attempt.latency_ms).label("latency_p50_ms"),
            _percentile(0.95, Attempt.latency_ms).label("latency_p95_ms"),
            _percentile(0.5, Attempt.first_token_ms).label("first_token_p50_ms"),
        )
        .where(
            Attempt.org_id == org_id,
            Attempt.purpose.is_not(None),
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
            SpendEvent.purpose.is_not(None),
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
        found = await db.execute(select(Model.id, Model.display_name).where(Model.id.in_(merged)))
        names = dict(found.tuples().all())
    groups = [
        CallGroup.model_validate({**values, "key": names.get(key) or str(key or "unlisted")})
        for key, values in merged.items()
    ]
    return sorted(groups, key=lambda group: (-group.cost_usd, group.key))


async def attempt_page(
    db: AsyncSession,
    org_id: UUID,
    first: date,
    last: date,
    *,
    outcome: str | None = None,
    purpose: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> AttemptPage:
    limit = min(limit, MAX_ROWS)
    query = (
        select(Attempt, Model.display_name)
        .outerjoin(Model, Model.id == Attempt.model_id)
        .where(
            Attempt.org_id == org_id,
            Attempt.purpose.not_in(UNLISTED),
            _window(Attempt.started_at, first, last),
        )
        .order_by(Attempt.started_at.desc(), Attempt.attempt_id.desc())
        .limit(limit + 1)
    )
    if outcome is not None:
        query = query.where(Attempt.outcome == outcome)
    if purpose is not None:
        query = query.where(Attempt.purpose == purpose)
    if cursor is not None:
        at, _, last_id = cursor.partition("_")
        query = query.where(
            tuple_(Attempt.started_at, Attempt.attempt_id)
            < tuple_(literal(datetime.fromisoformat(at)), literal(UUID(last_id)))
        )
    rows = (await db.execute(query)).all()
    items = [
        AttemptRow(
            call_id=attempt.effect_id,
            model=name,
            **{
                field: getattr(attempt, field)
                for field in AttemptRow.model_fields
                if field not in {"call_id", "model"}
            },
        )
        for attempt, name in rows[:limit]
    ]
    more = len(rows) > limit
    end = items[-1] if more else None
    return AttemptPage(
        items=items, next_cursor=f"{end.started_at.isoformat()}_{end.attempt_id}" if end else None
    )


async def tool_groups(db: AsyncSession, org_id: UUID, first: date, last: date) -> list[ToolGroup]:
    """``unfinished``: started, and no answer was recorded. Its effect outside is not known."""
    receipt = ConversationRunToolReceipt
    seconds = func.extract("epoch", receipt.updated_at - receipt.created_at)
    done = receipt.status == "completed"
    rows = await db.execute(
        select(
            receipt.tool_name,
            receipt.effect_kind,
            func.count().label("calls"),
            func.count().filter(done).label("completed"),
            func.count().filter(receipt.status == "auth_rejected").label("auth_rejected"),
            func.count().filter(receipt.status == "started").label("unfinished"),
            _percentile(0.95, case((done, seconds * 1000))).label("duration_p95_ms"),
        )
        .where(receipt.org_id == org_id, _window(receipt.created_at, first, last))
        .group_by(receipt.tool_name, receipt.effect_kind)
        .order_by(func.count().desc(), receipt.tool_name)
    )
    return [ToolGroup.model_validate(_whole(row)) for row in rows.mappings()]
