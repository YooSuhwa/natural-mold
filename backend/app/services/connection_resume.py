"""Connection records on runs: what a resume may still leave out (the optional links the
run it continues left out), and what a failed start needed."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import connection_requirements as requirements
from app.models.conversation_run import ConversationRun


async def left_out_by(db: AsyncSession, run_id: uuid.UUID) -> frozenset[requirements.LeftOut]:
    """The links ``run_id`` started without (its own record; columns only).

    Every run records what it left out when it starts, and a resume may only keep out what
    the run it continues left out, so a chain needs no walk: a link an earlier resume had
    again is strict from then on.
    """
    metadata = await db.scalar(
        select(ConversationRun.metadata_json).where(ConversationRun.id == run_id)
    )
    return requirements.left_out_of((metadata or {}).get(requirements.SKIPPED_KEY))


async def resume_left_out(
    db: AsyncSession, resume_run_id: uuid.UUID
) -> frozenset[requirements.LeftOut]:
    """For a stored resume run: what the run it continues left out.

    Reads columns only (callers hold runs loaded with ``raiseload``). A parent outside the
    resume's conversation or agent allows nothing: every link then resolves as required.
    """
    row = (
        await db.execute(
            select(
                ConversationRun.conversation_id,
                ConversationRun.agent_id,
                ConversationRun.parent_run_id,
            ).where(ConversationRun.id == resume_run_id)
        )
    ).one_or_none()
    if row is None or row.parent_run_id is None:
        return frozenset()
    metadata = await db.scalar(
        select(ConversationRun.metadata_json).where(
            ConversationRun.id == row.parent_run_id,
            ConversationRun.conversation_id == row.conversation_id,
            ConversationRun.agent_id == row.agent_id,
        )
    )
    return requirements.left_out_of((metadata or {}).get(requirements.SKIPPED_KEY))


async def store_connection(
    db: AsyncSession, run_id: uuid.UUID, items: Sequence[Mapping[str, Any]]
) -> None:
    """Keep a failed start's connection requirements (internal values) on the run, by
    column (callers hold runs loaded with ``raiseload``)."""
    if not items:
        return
    metadata = await db.scalar(
        select(ConversationRun.metadata_json).where(ConversationRun.id == run_id)
    )
    stored = {**(metadata or {}), requirements.CONNECTION_KEY: [dict(item) for item in items]}
    await db.execute(
        update(ConversationRun).where(ConversationRun.id == run_id).values(metadata_json=stored)
    )


__all__ = ["left_out_by", "resume_left_out", "store_connection"]
