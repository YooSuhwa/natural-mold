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

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_runs.sources import AGENT_SOURCES, USER_STEER
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.token_usage import TokenUsage

# On the run an agent's input started: the source that input was sent as.
INBOX_SOURCE_KEY: Final = "inbox_source"
_GOAL_INPUT_KEY: Final = "goal_followup_input_id"


def automatic_input() -> ColumnElement[bool]:
    """A queued input an agent sent, directly or as an instruction that rolled over."""
    rolled = exists(
        select(ConversationRunSteer.id).where(
            ConversationRunSteer.queued_input_id == ConversationRunInput.id,
            ConversationRunSteer.source != USER_STEER,
        )
    )
    return or_(
        ConversationRunInput.source.in_(AGENT_SOURCES),
        and_(ConversationRunInput.source == "steer", rolled),
    )


async def origin_source(db: AsyncSession, queued: ConversationRunInput) -> str | None:
    """The agent source ``queued`` was sent as, or ``None`` for what the user typed."""
    if queued.source in AGENT_SOURCES:
        return queued.source
    if queued.source != "steer":
        return None
    source = await db.scalar(
        select(ConversationRunSteer.source).where(ConversationRunSteer.queued_input_id == queued.id)
    )
    return source if source in AGENT_SOURCES else None


async def _streak(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> list[uuid.UUID]:
    """The latest runs agents started, back to the last one the user started."""
    limit = settings.inbox_auto_run_limit
    rows = (
        await db.execute(
            select(ConversationRun.id, ConversationRun.source, ConversationRun.metadata_json)
            .where(
                ConversationRun.conversation_id == conversation_id,
                private_run_predicate(context),
            )
            .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
            # A resume continues the run it follows and a goal follow-up has its own
            # limit: neither counts, neither ends the streak.
            .limit(limit * 4 + 8)
        )
    ).all()
    streak: list[uuid.UUID] = []
    for run_id, source, metadata in rows:
        metadata = metadata if isinstance(metadata, dict) else {}
        if source == "resume" or _GOAL_INPUT_KEY in metadata:
            continue
        if not metadata.get(INBOX_SOURCE_KEY):
            break
        streak.append(run_id)
        if len(streak) >= limit:
            break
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
    streak = await _streak(db, conversation_id, context)
    if len(streak) >= settings.inbox_auto_run_limit:
        return True
    ceiling = settings.inbox_auto_run_cost_limit
    if not streak or ceiling <= 0:
        return False
    spent = await db.scalar(
        select(func.coalesce(func.sum(TokenUsage.estimated_cost), 0)).where(
            TokenUsage.run_id.in_(streak)
        )
    )
    return Decimal(str(spent or 0)) >= Decimal(str(ceiling))
