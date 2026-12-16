"""End connection waits that ran out or lost their target, and roll every wait back
(2-5 "정리", rollout "되돌리기").

Cleanup runs in the check job's 5-second cycle, before the claim. It looks at ``waiting``
and ``verifying`` waits whose lease is free or run out; ``continuing`` waits are never
cleaned (their submission decides). An expired wait becomes ``expired``: an input wait
also cancels its pending input through the input-cancel path, so the card puts the sent
text back. A wait whose target ended, protection included, or whose user lost the
membership (the job's steps 1 and 2) becomes ``superseded``: a checkpoint wait also when
its run was resumed or ended another way (the inbox, the user's own answer). An expired
checkpoint wait ends alone; its run stays interrupted for the card.

Lock order (2-5): the expiry and the rollback take the conversation execution lock
before the wait row; a target that ended is settled on the wait row alone. When the
conversation can no longer run (an archived agent) or the user's membership is gone,
only the wait row is locked and only the wait ends; inputs and runs stay as they are.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from fastapi import HTTPException
from sqlalchemy import ColumnElement, Text, and_, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.client import AuthzUnavailable
from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.org_context import OrgContext
from app.authz.private_actor import exists_per_row, private_actor_current_rows
from app.database import SessionTenant, async_session, platform_session, tenant_session
from app.exceptions import AppError
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait
from app.schemas.conversation_gate import WEB_PUBLISHED_KEY
from app.services import tool_connection_wait_worker as worker
from app.services.conversation_run_queue_mutations import (
    delete_pending_input,
    lock_owned_conversation,
    require_queue_executable,
)

logger = logging.getLogger(__name__)

CLEANABLE: Final = ("waiting", "verifying")
ROLLED_BACK: Final = "rolled_back"


def lease_free(now: datetime) -> ColumnElement[bool]:
    return or_(ToolConnectionWait.lease_until.is_(None), ToolConnectionWait.lease_until < now)


def _published(dialect: str) -> ColumnElement[bool]:
    """The company's web input policy protects its web chats: published, or a mark that is
    not a boolean, which ``current_web_ingress_policy`` refuses as a stale policy. The mark
    is compared in its JSON form, never cast to a boolean, so one company's malformed mark
    cannot fail the selection of every company."""
    if dialect == "sqlite":
        mark = func.json_type(Tenant.settings, f"$.{WEB_PUBLISHED_KEY}")
    else:
        mark = cast(Tenant.settings[WEB_PUBLISHED_KEY], Text)
    return func.coalesce(mark, "false") != "false"


def _target_gone(dialect: str) -> ColumnElement[bool]:
    """A cheap filter of the job's steps 1 and 2 (``end_wait`` decides with the same
    ``resolve_conversation_actor`` and ``worker.target_open``): the input left the queue, a
    run follows the failed one, a checkpoint wait's run is no longer interrupted or has a
    resume, the conversation changed agent or is protected, or the user's membership is
    gone. Protected is ``queue_admission_policy``'s rule: the input's admission pin, or a
    standard web chat in a company whose web input policy is published (since the wait
    began, 2-A19b); a checkpoint wait's web chat has no input, the conversation and its
    agent are the chat (``require_unprotected_resume``).

    PostgreSQL may run an EXISTS once for all waits (a hashed subplan, without the wait's
    own values); tables tied to each other only through the wait, or joined to each other
    inside one check, would then pair every row of one with every row of the other. So the
    web chat's input, agent, conversation and company are four checks, each of one table
    on the wait's own ids: the input's agent is the wait's agent (both are the
    conversation's when the wait opens, and a purge clears the input's). The run order
    compares with the wait's own source run id, which keeps that check per wait; every
    other check is run per wait (``exists_per_row``), so a cycle reads a few rows per wait
    and not every company's chats, inputs or members."""
    pending = exists_per_row(
        ConversationRunInput.id == ToolConnectionWait.input_id,
        ConversationRunInput.status == "pending",
    )
    pinned = exists_per_row(
        ConversationRunInput.id == ToolConnectionWait.input_id,
        ConversationRunInput.admission_policy_snapshot["mode"].as_string() != "off",
    )
    web_chat = and_(
        exists_per_row(
            Agent.id == ToolConnectionWait.agent_id,
            Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
        ),
        exists_per_row(
            Conversation.id == ToolConnectionWait.conversation_id,
            Conversation.source.in_(("draft", "ui")),
        ),
        exists_per_row(Tenant.id == ToolConnectionWait.tenant_id, _published(dialect)),
    )
    web_protected = and_(
        exists_per_row(
            ConversationRunInput.id == ToolConnectionWait.input_id,
            ConversationRunInput.source == "chat",
            ConversationRunInput.agent_id == ToolConnectionWait.agent_id,
        ),
        web_chat,
    )
    run_ended = or_(
        ~exists_per_row(
            ConversationRun.id == ToolConnectionWait.source_run_id,
            ConversationRun.status == "interrupted",
        ),
        exists_per_row(
            ConversationRun.parent_run_id == ToolConnectionWait.source_run_id,
            ConversationRun.source == "resume",
        ),
    )
    source = aliased(ConversationRun)
    newer = aliased(ConversationRun)
    followed = exists().where(
        source.id == ToolConnectionWait.source_run_id,
        newer.conversation_id == ToolConnectionWait.conversation_id,
        or_(
            newer.created_at > source.created_at,
            and_(
                newer.created_at == source.created_at,
                newer.id > ToolConnectionWait.source_run_id,
            ),
        ),
    )
    same_agent = exists_per_row(
        Conversation.id == ToolConnectionWait.conversation_id,
        Conversation.agent_id == ToolConnectionWait.agent_id,
    )
    return or_(
        and_(ToolConnectionWait.target_kind == "input", ~pending),
        and_(ToolConnectionWait.target_kind == "retry", followed),
        and_(
            ToolConnectionWait.target_kind != "checkpoint",
            or_(~same_agent, pinned, web_protected),
        ),
        and_(
            ToolConnectionWait.target_kind == "checkpoint",
            or_(run_ended, ~same_agent, web_chat),
        ),
        ~private_actor_current_rows(ToolConnectionWait),
    )


def cleanup_due(now: datetime, dialect: str) -> ColumnElement[bool]:
    """A ``waiting`` or ``verifying`` wait, lease free or run out, that expired or whose
    target seems to have ended: the cleanup's candidates and its company selection."""
    return and_(
        ToolConnectionWait.status.in_(CLEANABLE),
        lease_free(now),
        or_(ToolConnectionWait.expires_at <= now, _target_gone(dialect)),
    )


@dataclass(frozen=True, slots=True)
class EndingWait:
    id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    target_kind: str
    input_id: uuid.UUID | None
    source_run_id: uuid.UUID | None
    expired: bool
    slots: tuple[dict[str, Any], ...] = ()


async def cleanup_candidates(
    db: AsyncSession, tenant_id: uuid.UUID, *, limit: int = worker.CLAIM_LIMIT
) -> list[EndingWait]:
    now = utc_now_naive()
    rows = await db.execute(
        select(
            ToolConnectionWait.id,
            ToolConnectionWait.user_id,
            ToolConnectionWait.conversation_id,
            ToolConnectionWait.target_kind,
            ToolConnectionWait.input_id,
            ToolConnectionWait.source_run_id,
            ToolConnectionWait.expires_at,
            ToolConnectionWait.slots,
        )
        .where(
            ToolConnectionWait.tenant_id == tenant_id,
            cleanup_due(now, db.get_bind().dialect.name),
        )
        .order_by(ToolConnectionWait.expires_at, ToolConnectionWait.id)
        .limit(limit)
    )
    await db.rollback()
    return [
        EndingWait(
            wait_id,
            tenant_id,
            user_id,
            conversation_id,
            kind,
            input_id,
            run_id,
            ends <= now,
            tuple(dict(slot) for slot in slots or () if isinstance(slot, Mapping)),
        )
        for wait_id, user_id, conversation_id, kind, input_id, run_id, ends, slots in rows.tuples()
    ]


async def lock_conversation_first(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> bool:
    """Take the conversation execution lock (2-5 lock order); ``False`` when the
    conversation cannot run any more, and then nothing is held.

    An authorization outage says nothing about the conversation: it is raised as
    ``authz_unavailable`` after the rollback, also when the queue reports it as its 404,
    so the caller changes nothing and the wait is left for later."""
    try:
        await require_queue_executable(db, conversation_id, context)
        await lock_owned_conversation(db, conversation_id=conversation_id, context=context)
    except (HTTPException, AppError) as error:
        await db.rollback()
        cause = error.__cause__ if isinstance(error, HTTPException) else error
        if isinstance(cause, AppError) and cause.code == "authz_unavailable":
            raise cause from None
        return False
    return True


async def _lock_wait(
    db: AsyncSession, wait_id: uuid.UUID, statuses: tuple[str, ...]
) -> ToolConnectionWait | None:
    query = select(ToolConnectionWait).where(
        ToolConnectionWait.id == wait_id, ToolConnectionWait.status.in_(statuses)
    )
    if statuses == CLEANABLE:
        query = query.where(lease_free(utc_now_naive()))
    return await db.scalar(query.with_for_update().execution_options(populate_existing=True))


async def _actor(
    db: AsyncSession, conversation_id: uuid.UUID, user_id: uuid.UUID
) -> OrgContext | None:
    """The wait user's context; ``None`` without the membership. An authorization outage
    is raised: the wait is left for the next cycle."""
    try:
        return await resolve_conversation_actor(db, conversation_id, user_id)
    except (AppError, HTTPException) as error:
        await db.rollback()
        if isinstance(error, AppError) and error.code == "authz_unavailable":
            raise
        return None


async def _end_only(db: AsyncSession, ending: EndingWait, status: str) -> bool:
    wait = await _lock_wait(db, ending.id, CLEANABLE)
    if wait is None:
        await db.rollback()
        return False
    wait.status = status
    from app.services.execution_contract.chat import end_retry

    await end_retry(db, wait)
    await db.commit()
    logger.info("tool connection wait %s wait_id=%s", status, ending.id)
    return True


async def end_wait(ending: EndingWait) -> None:
    """Expire or supersede one cleanup candidate in its user's company session.

    An expired input wait cancels its pending input first; that cancel cancels the
    input's waits, so the wait's own ``expired`` is written after it.
    """
    scope = SessionTenant(ending.tenant_id, ending.user_id)
    async with tenant_session(scope, maker=async_session) as db:
        context = await _actor(db, ending.conversation_id, ending.user_id)
        if context is None:
            await _end_only(db, ending, "expired" if ending.expired else "superseded")
            return
        if not ending.expired:
            still_open = await worker.target_open(db, context, ending)
            await db.rollback()
            if not still_open and await _end_only(db, ending, "superseded"):
                await worker.wake_queue(ending.conversation_id)
            return
        if not await lock_conversation_first(db, ending.conversation_id, context):
            await _end_only(db, ending, "expired")
            return
        wait = await _lock_wait(db, ending.id, CLEANABLE)
        if wait is None:
            await db.rollback()
            return
        if ending.target_kind == "input" and ending.input_id is not None:
            queued = await db.scalar(
                select(ConversationRunInput)
                .where(ConversationRunInput.id == ending.input_id)
                .execution_options(populate_existing=True)
            )
            if queued is not None and queued.status == "pending":
                await delete_pending_input(
                    db,
                    conversation_id=ending.conversation_id,
                    input_id=queued.id,
                    context=context,
                    expected_revision=queued.revision,
                )
        wait.status = "expired"
        from app.services.execution_contract.chat import end_retry

        await end_retry(db, wait)
        await db.commit()
        logger.info("tool connection wait expired wait_id=%s", ending.id)
    await worker.wake_queue(ending.conversation_id)


async def clean_up_waits(tenant_id: uuid.UUID) -> None:
    """One company's cleanup; a wait that fails is logged and tried in the next cycle."""
    async with tenant_session(SessionTenant(tenant_id), maker=async_session) as db:
        candidates = await cleanup_candidates(db, tenant_id)
    for ending in candidates:
        try:
            await end_wait(ending)
        except Exception as error:
            logger.warning(
                "tool connection wait cleanup failed id=%s error_type=%s",
                ending.id,
                type(error).__name__,
            )


async def roll_back_wait(
    tenant_id: uuid.UUID, wait_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> bool:
    """End one active wait as ``released``/``rolled_back`` (rollout); ``continuing`` too.

    The conversation lock comes first, so no submission is half done; one that commits
    later rolls back on its lease check. Without the user's membership, or during an
    authorization outage, only the wait row is locked. The input or run stays as it is:
    the queue runs the input into the stage 1 card, a failed run keeps its stage 1 card.
    """
    async with tenant_session(SessionTenant(tenant_id, user_id), maker=async_session) as db:
        try:
            context = await _actor(db, conversation_id, user_id)
        except (AppError, AuthzUnavailable):
            await db.rollback()
            context = None
        if context is not None:
            with suppress(AppError):
                await lock_conversation_first(db, conversation_id, context)
        wait = await _lock_wait(db, wait_id, ACTIVE)
        if wait is None:
            await db.rollback()
            return False
        wait.status = "released"
        wait.continuation = ROLLED_BACK
        wait.lease_until = None
        wait.lease_token = None
        await db.commit()
        return True


async def active_waits() -> list[tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]]:
    """``(tenant_id, wait_id, user_id, conversation_id)`` of every active wait."""
    async with platform_session("tool_connection_waits.release", maker=async_session) as db:
        tenants = list(
            await db.scalars(
                select(ToolConnectionWait.tenant_id)
                .where(ToolConnectionWait.status.in_(ACTIVE))
                .group_by(ToolConnectionWait.tenant_id)
                .order_by(ToolConnectionWait.tenant_id)
            )
        )
    found: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]] = []
    for tenant_id in tenants:
        async with tenant_session(SessionTenant(tenant_id), maker=async_session) as db:
            rows = await db.execute(
                select(
                    ToolConnectionWait.id,
                    ToolConnectionWait.user_id,
                    ToolConnectionWait.conversation_id,
                )
                .where(
                    ToolConnectionWait.tenant_id == tenant_id,
                    ToolConnectionWait.status.in_(ACTIVE),
                )
                .order_by(ToolConnectionWait.id)
            )
            found += [(tenant_id, *row) for row in rows.tuples()]
    return found


async def release_all_waits() -> int:
    """The rollback command: every active wait ends as ``released``/``rolled_back``;
    no row is deleted. Returns how many waits this run ended."""
    released = 0
    for tenant_id, wait_id, user_id, conversation_id in await active_waits():
        if await roll_back_wait(tenant_id, wait_id, user_id, conversation_id):
            released += 1
    return released


__all__ = [
    "CLEANABLE",
    "EndingWait",
    "active_waits",
    "clean_up_waits",
    "cleanup_candidates",
    "cleanup_due",
    "end_wait",
    "lock_conversation_first",
    "release_all_waits",
    "roll_back_wait",
]
