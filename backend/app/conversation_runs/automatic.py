"""Runs a conversation starts without anything typed by its user.

A subagent's result, a parent's follow-up and a message from another conversation each
start a run when the conversation is idle. Left alone they could keep starting runs, so a
conversation may start only so many in a row, and spend only so much on them, before its
user says something. Past that the input waits: it is not lost, and the next run the user
starts clears the count.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Final

from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_runs.sources import AGENT_SOURCES
from app.feature_settings import ASYNC_PARENT_AUTO_RUNS, effective_limit
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.token_usage import TokenUsage

INBOX_SOURCE_KEY: Final = "inbox_source"
_GOAL_INPUT_KEY: Final = "goal_followup_input_id"


def automatic_input() -> ColumnElement[bool]:
    """A queued input an agent sent (also one that rolled over from a run that ended)."""
    return ConversationRunInput.source.in_(AGENT_SOURCES)


async def _streak(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    context: OrgContext,
    limit: int,
    *,
    collaboration: bool = False,
    exclude: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """The latest runs agents started, back to the last one the user started."""
    ordinary = select(
        ConversationRun.id,
        ConversationRun.metadata_json[INBOX_SOURCE_KEY].as_string().label("origin"),
        ConversationRun.created_at,
    ).where(
        ConversationRun.conversation_id == conversation_id,
        private_run_predicate(context),
        ConversationRun.source != "resume",
        ConversationRun.metadata_json[_GOAL_INPUT_KEY].as_string().is_(None),
    )
    if collaboration:
        from app.models.team import Delivery, Team

        # Only a receipt under the private parent counts. An approval resume or
        # user-provided metadata must never add to (or reset) this streak.
        linked = (
            select(ConversationRun.id, literal("team_message"), ConversationRun.created_at)
            .join(Delivery, Delivery.run_id == ConversationRun.id)
            .join(Team, Team.id == Delivery.team_id)
            .where(
                Team.conversation_id == conversation_id,
                Team.tenant_id == context.tenant_id,
                Team.org_id == context.org_id,
                Team.user_id == context.user_id,
                private_run_predicate(context),
                ConversationRun.source == "resume",
                ConversationRun.metadata_json["team_reply_resume"]["question"]
                .as_string()
                .is_not(None),
            )
        )
        if exclude:
            ordinary = ordinary.where(ConversationRun.id != exclude)
            linked = linked.where(ConversationRun.id != exclude)
        history = ordinary.union(linked).subquery()
    else:
        history = ordinary.subquery()
    rows = await db.execute(
        select(history.c.id, history.c.origin)
        .order_by(history.c.created_at.desc(), history.c.id.desc())
        .limit(limit)
    )
    streak: list[uuid.UUID] = []
    for run_id, inbox_source in rows:
        if not inbox_source:
            break
        streak.append(run_id)
    return streak


async def limit_reached(db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext) -> bool:
    """Whether the next run must be one the user starts."""
    waiting = await db.scalar(
        select(ConversationRunInput.id)
        .where(
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.status == "pending",
            automatic_input(),
        )
        .limit(1)
    )
    if waiting is None:
        return False
    return await automatic_limit_reached(db, conversation_id, context)


async def automatic_limit_reached(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    context: OrgContext,
    *,
    team_price: Decimal | None = None,
    exclude: uuid.UUID | None = None,
) -> bool:
    limit = min(
        settings.inbox_auto_run_limit,
        await effective_limit(db, ASYNC_PARENT_AUTO_RUNS, context),
    )
    streak = await _streak(
        db, conversation_id, context, limit, collaboration=team_price is not None, exclude=exclude
    )
    if len(streak) >= limit:
        return True
    ceiling = settings.inbox_auto_run_cost_limit
    if team_price is not None and ceiling > 0:
        from app.models.execution_contract import Reservation
        from app.models.team import Delivery

        totals = {
            key: Decimal(str(amount or 0))
            for key, amount in await db.execute(
                select(TokenUsage.run_id, func.sum(TokenUsage.estimated_cost))
                .where(TokenUsage.run_id.in_(streak))
                .group_by(TokenUsage.run_id)
            )
        }
        for key, actual, maximum in await db.execute(
            select(Delivery.run_id, Reservation.actual_amount, Reservation.max_amount)
            .join(Reservation, Reservation.reservation_id == Delivery.reservation_id)
            .where(
                Delivery.run_id.in_(streak),
                Delivery.tenant_id == context.tenant_id,
                Delivery.org_id == context.org_id,
                Delivery.user_id == context.user_id,
                Reservation.state != "released",
            )
        ):
            # Reserved or uncertain usage retains the ceiling until reconciled.
            totals[key] = max(totals.get(key, Decimal(0)), maximum if actual is None else actual)
        return sum(totals.values(), team_price) > Decimal(str(ceiling))
    if not streak or ceiling <= 0:
        return False
    spent = await db.scalar(
        select(func.coalesce(func.sum(TokenUsage.estimated_cost), 0)).where(
            TokenUsage.run_id.in_(streak)
        )
    )
    return Decimal(str(spent or 0)) >= Decimal(str(ceiling))
