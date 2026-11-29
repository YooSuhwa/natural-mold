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

from sqlalchemy import func, select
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

# On the run an agent's input started: the source that input was sent as.
INBOX_SOURCE_KEY: Final = "inbox_source"
_GOAL_INPUT_KEY: Final = "goal_followup_input_id"


def automatic_input() -> ColumnElement[bool]:
    """A queued input an agent sent (also one that rolled over from a run that ended)."""
    return ConversationRunInput.source.in_(AGENT_SOURCES)


async def _streak(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext, limit: int
) -> list[uuid.UUID]:
    """The latest runs agents started, back to the last one the user started."""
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
    # The organization may allow fewer than the installation, never more.
    limit = min(
        settings.inbox_auto_run_limit,
        await effective_limit(db, ASYNC_PARENT_AUTO_RUNS, context),
    )
    streak = await _streak(db, conversation_id, context, limit)
    if len(streak) >= limit:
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
