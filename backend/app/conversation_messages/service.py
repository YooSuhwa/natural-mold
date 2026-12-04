"""Send a request to another conversation, and send its answer back once."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.memory_paths import origin_run
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_reference import queries
from app.conversation_reference.queries import ReferenceScope
from app.conversation_runs.automatic import INBOX_SOURCE_KEY
from app.conversation_runs.inbox import AgentInput, InboxReceipt, admit_inbox_post
from app.conversation_runs.sources import CONVERSATION_MESSAGE
from app.database import async_session, platform_session, tenant_session
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.feature_settings import (
    CONVERSATION_MESSAGES,
    CONVERSATION_MESSAGES_RECEIVE,
    decide,
    load_stored,
)
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.user import User
from app.services.conversation_run_queue_persistence import InputSender

logger = logging.getLogger(__name__)
MAX_SENDS_PER_RUN: Final = 3
SEND_ACTION: Final = "conversation.message_send"
REPLY_ACTION: Final = "conversation.message_reply"
_ENDED: Final = frozenset({"completed", "failed", "canceled", "stale"})
_NO_ANSWER: Final = "(The conversation finished without a final answer.)"


class SendRefused(Exception):
    """The agent asked for something it may not have; the message is for the agent."""


@dataclass(frozen=True, slots=True)
class SendScope:
    """The conversation the request comes from and the run of it that is calling."""

    context: OrgContext
    agent_id: uuid.UUID
    conversation_id: uuid.UUID
    run_id: uuid.UUID


async def _audit(
    db: AsyncSession,
    context: OrgContext,
    *,
    action: str,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID | None,
    metadata: dict[str, str],
) -> None:
    from app.services.conversation_audit_service import record_conversation_audit

    owner = await db.get(User, context.user_id)
    if owner is None:
        return
    await record_conversation_audit(
        db,
        user=CurrentUser(id=owner.id, email=owner.email, name=owner.name),
        request=None,
        action=action,
        conversation_id=conversation_id,
        agent_id=agent_id,
        metadata=metadata,
    )


async def _check_send_limit(
    db: AsyncSession, scope: SendScope, target_id: uuid.UUID, delivery_key: str
) -> None:
    # A rolled-over steer's input has no delivery key. Count its original receipt once.
    requests = (
        select(ConversationRunInput.conversation_id, ConversationRunInput.delivery_key)
        .where(
            ConversationRunInput.sender_run_id == scope.run_id,
            ConversationRunInput.source == CONVERSATION_MESSAGE,
            ConversationRunInput.delivery_key.is_not(None),
        )
        .union_all(
            select(ConversationRunSteer.conversation_id, ConversationRunSteer.delivery_key).where(
                ConversationRunSteer.sender_run_id == scope.run_id,
                ConversationRunSteer.source == CONVERSATION_MESSAGE,
                ConversationRunSteer.delivery_key.is_not(None),
            )
        )
    )
    sent = (await db.execute(requests)).all()
    for destination, key in sent:
        if key == delivery_key:
            if destination != target_id:
                raise SendRefused(
                    "This tool call has already sent a request to another conversation."
                )
            return
    # Deleting a destination cascades its inbox, but the sender's audit survives.
    # Older audits did not store the delivery key; the surviving inbox handles their retries.
    audited = (
        await db.scalars(
            select(AuditEvent.event_metadata["delivery_key"].as_string()).where(
                AuditEvent.target_type == "conversation",
                AuditEvent.target_id == str(scope.conversation_id),
                AuditEvent.action == SEND_ACTION,
                AuditEvent.event_metadata["sender_run_id"].as_string() == str(scope.run_id),
            )
        )
    ).all()
    if delivery_key in audited:
        raise SendRefused("This tool call has already sent a request which is no longer available.")
    if max(len(sent), len(audited)) >= MAX_SENDS_PER_RUN:
        raise SendRefused(
            f"This run has already sent {MAX_SENDS_PER_RUN} requests, which is the limit."
        )


async def send(
    db: AsyncSession,
    scope: SendScope,
    target_id: uuid.UUID,
    message: str,
    *,
    expect_reply: bool,
    tool_call_id: str,
) -> tuple[InboxReceipt, str]:
    """Record the request in the target's inbox. Returns the receipt and the target's title.

    The caller commits and, for a ``next_run`` receipt, dispatches the target's queue.
    """
    # All destinations have the same agent as the caller. Its canonical lifecycle lock
    # serializes parallel sends before they count receipts, without locking the sender's
    # conversation. post_to_inbox extends the same proof to the chosen target.
    if isinstance(scope.context, RoomExecutionContext):
        raise SendRefused("This conversation cannot send requests now.")
    try:
        await acquire_execution_proof(db, scope.context, root_agent_id=scope.agent_id)
    except AppError as refused:
        if refused.status >= 500:
            raise
        raise SendRefused("This conversation cannot send requests now.") from refused
    stored = await load_stored(db, scope.context)
    if decide(CONVERSATION_MESSAGES, stored).value is not True:
        raise SendRefused("Sending requests to other conversations is turned off.")
    if decide(CONVERSATION_MESSAGES_RECEIVE, stored).value is not True:
        raise SendRefused(
            "The user has turned off requests from other conversations, so nothing was sent."
        )
    message = message.strip()
    if not message:
        raise SendRefused("The message is empty.")
    title = await queries.message_target(
        db, ReferenceScope(scope.context, scope.agent_id, scope.conversation_id), target_id
    )
    if title is None:
        raise SendRefused(
            "No such conversation. Use search_conversations to find the conversation's id."
        )
    calling = await db.scalar(
        select(ConversationRun).where(
            ConversationRun.id == scope.run_id,
            ConversationRun.conversation_id == scope.conversation_id,
            ConversationRun.agent_id == scope.agent_id,
            private_scope_predicate(ConversationRun, scope.context),
        )
    )
    # A run that resumes an approval is the run it resumes: what started that one counts.
    first = await origin_run(db, calling) if calling is not None else None
    metadata = first.metadata_json if first is not None else None
    if first is None or (isinstance(metadata, dict) and metadata.get(INBOX_SOURCE_KEY)):
        # Nothing the user typed started this run: it answers, it does not ask on.
        raise SendRefused(
            "This run was started by a message from another conversation or a background "
            "result, so it cannot send requests. Tell the user what you would have sent."
        )
    delivery_key = f"{scope.run_id}:{tool_call_id}"
    await _check_send_limit(db, scope, target_id, delivery_key)
    own_title = await db.scalar(
        select(queries.visible_title(scope.context)).where(Conversation.id == scope.conversation_id)
    )
    try:
        receipt = await admit_inbox_post(
            db,
            AgentInput(
                conversation_id=target_id,
                context=scope.context,
                source="conversation_message",
                text=message,
                delivery_key=delivery_key,
                sender=InputSender(scope.conversation_id, scope.run_id),
                details={
                    "from-conversation": str(scope.conversation_id),
                    "from-title": own_title or "",
                    "reply": "expected" if expect_reply else "none",
                },
            ),
        )
    except (AppError, HTTPException) as refused:
        status = refused.status if isinstance(refused, AppError) else refused.status_code
        if status >= 500:
            raise
        raise SendRefused("That conversation cannot receive requests now.") from refused
    if receipt.created:
        row = receipt.input or receipt.steer
        assert row is not None  # noqa: S101 - a receipt always carries one of the two rows
        row.reply_state = "expected" if expect_reply else None
        await _audit(
            db,
            scope.context,
            action=SEND_ACTION,
            conversation_id=scope.conversation_id,
            agent_id=scope.agent_id,
            metadata={
                "target_conversation_id": str(target_id),
                "sender_run_id": str(scope.run_id),
                "delivery_key": delivery_key,
                "placement": receipt.placement,
                "reply": "expected" if expect_reply else "none",
            },
        )
    await db.flush()
    return receipt, title


async def after_send(target_id: uuid.UUID, receipt: InboxReceipt) -> None:
    if receipt.placement == "next_run":
        from app.services.conversation_run_queue_worker import dispatch_next_for_conversation

        # A run worker leaves the start to the API's queue recovery.
        await dispatch_next_for_conversation(target_id)


async def _resume_chain(db: AsyncSession, run: ConversationRun) -> list[uuid.UUID]:
    """``run`` and the runs it resumes: the request was handled somewhere along them."""
    if run.source != "resume" or run.parent_run_id is None:
        return [run.id]
    columns = (ConversationRun.id, ConversationRun.parent_run_id, ConversationRun.source)
    chain = select(*columns).where(ConversationRun.id == run.id).cte(recursive=True)
    # UNION also terminates on a corrupt cycle. Long, valid chains keep their replies.
    chain = chain.union(
        select(*columns).where(
            chain.c.source == "resume",
            ConversationRun.id == chain.c.parent_run_id,
            ConversationRun.conversation_id == run.conversation_id,
            ConversationRun.status == "interrupted",
        )
    )
    return list(await db.scalars(select(chain.c.id)))


async def _owed(
    db: AsyncSession, conversation_id: uuid.UUID, run_ids: list[uuid.UUID]
) -> Sequence[tuple[type[ConversationRunInput | ConversationRunSteer], uuid.UUID]]:
    """The IDs of requests these runs handled whose reply has not been sent.

    Read without row locks: the inbox takes one reply per request (its delivery key), so
    two senders racing here still leave one reply.
    """
    started = await db.scalars(
        select(ConversationRunInput.id).where(
            ConversationRunInput.source == CONVERSATION_MESSAGE,
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.reply_state == "expected",
            ConversationRunInput.run_id.in_(run_ids),
        )
    )
    given = await db.scalars(
        select(ConversationRunSteer.id)
        .outerjoin(
            ConversationRunInput, ConversationRunInput.id == ConversationRunSteer.queued_input_id
        )
        .where(
            ConversationRunSteer.conversation_id == conversation_id,
            ConversationRunSteer.source == CONVERSATION_MESSAGE,
            ConversationRunSteer.reply_state == "expected",
            # Taken by the run at a model call, or rolled over into the input it started with.
            ((ConversationRunSteer.status == "applied") & ConversationRunSteer.run_id.in_(run_ids))
            | (
                (ConversationRunSteer.status == "queued") & ConversationRunInput.run_id.in_(run_ids)
            ),
        )
    )
    return [(ConversationRunInput, item_id) for item_id in started] + [
        (ConversationRunSteer, steer_id) for steer_id in given
    ]


async def _answer(
    db: AsyncSession, run: ConversationRun, target: Conversation, context: OrgContext
) -> tuple[str, str]:
    if run.status != "completed":
        return f"The conversation's run did not finish ({run.error_code or run.status}).", "error"
    from app.approvals.api_runs import final_answer
    from app.services.chat.secrets import collect_conversation_secret_values

    secrets = await collect_conversation_secret_values(db, target, context)
    text = await final_answer(db, context, target.id, secrets, run_id=run.id)
    return text.strip() or _NO_ANSWER, "success"


async def send_reply(
    db: AsyncSession,
    row: ConversationRunInput | ConversationRunSteer,
    run: ConversationRun,
    answer: tuple[str, str],
    context: OrgContext,
    *,
    sender_id: uuid.UUID,
    title: str,
) -> InboxReceipt | None:
    """Send to the request's verified origin. The inbox rechecks both ends on write."""
    text, status = answer
    try:
        receipt = await admit_inbox_post(
            db,
            AgentInput(
                conversation_id=sender_id,
                context=context,
                source="conversation_reply",
                text=text,
                # One reply per request, whatever the run that ends up answering it.
                delivery_key=str(row.id),
                sender=InputSender(run.conversation_id, run.id),
                details={
                    "from-conversation": str(run.conversation_id),
                    "from-title": title,
                    "status": status,
                },
            ),
        )
    except (AppError, HTTPException) as refused:
        code = refused.status if isinstance(refused, AppError) else refused.status_code
        if code not in (403, 404):
            raise
        # The sender is gone or can no longer run its agent: nobody is left to answer.
        row.reply_state = "sent"
        logger.info("conversation reply not deliverable request=%s status=%s", row.id, code)
        await db.flush()
        return None
    row.reply_state = "sent"
    if receipt.created:
        await _audit(
            db,
            context,
            action=REPLY_ACTION,
            conversation_id=run.conversation_id,
            agent_id=run.agent_id,
            metadata={
                "sender_conversation_id": str(sender_id),
                "request_id": str(row.id),
                "status": status,
                "placement": receipt.placement,
            },
        )
    await db.flush()
    return receipt if receipt.created else None


async def _reply_title(db: AsyncSession, scope: ReferenceScope, sender_id: uuid.UUID) -> str | None:
    """Reauthorize both ordinary endpoints before opening the responding run's checkpoint."""
    from app.services.conversation_run_steers import lock_steer_conversation

    title = await queries.message_target(
        db, ReferenceScope(scope.context, scope.agent_id, sender_id), scope.conversation_id
    )
    if title is None:
        return None
    # This is the same recipient lock and current run permission as the subsequent inbox
    # post. Acquire it before reading the answering agent's secrets or output.
    try:
        authorized_agent = await lock_steer_conversation(db, sender_id, scope.context)
    except (AppError, HTTPException) as refused:
        code = refused.status if isinstance(refused, AppError) else refused.status_code
        if code not in (403, 404):
            raise
        return None
    return title if authorized_agent == scope.agent_id else None


async def reply_for_run(run_id: uuid.UUID, context: OrgContext) -> None:
    """Send the replies a run owes, each in its own transaction, then start what they became."""
    if isinstance(context, RoomExecutionContext):
        return
    # Read only routing columns until both ordinary conversations have been verified.
    finished = (
        select(ConversationRun)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(
            ConversationRun.id == run_id,
            ConversationRun.is_active.is_(False),
            ConversationRun.status.in_(_ENDED),
            ConversationRun.agent_id == Conversation.agent_id,
            Conversation.source == "ui",
            Conversation.agent_lifecycle_state == "active",
            private_scope_predicate(Conversation, context),
            private_scope_predicate(ConversationRun, context),
        )
        .options(
            load_only(
                ConversationRun.id,
                ConversationRun.conversation_id,
                ConversationRun.agent_id,
                ConversationRun.source,
                ConversationRun.parent_run_id,
                ConversationRun.status,
                ConversationRun.error_code,
            )
        )
    )
    async with tenant_session(context, maker=async_session) as db:
        run = await db.scalar(finished)
        if run is None:
            return
        owed = await _owed(db, run.conversation_id, await _resume_chain(db, run))
    answer = None
    for model, row_id in owed:
        async with tenant_session(context, maker=async_session) as db:
            run = await db.scalar(finished)
            if run is None or run.agent_id is None:
                return
            row = await db.scalar(
                select(model)
                .options(load_only(model.id, model.sender_conversation_id))
                .where(
                    model.id == row_id,
                    model.conversation_id == run.conversation_id,
                    model.source == CONVERSATION_MESSAGE,
                    model.reply_state == "expected",
                )
            )
            if row is None:
                continue
            sender_id = row.sender_conversation_id
            title = (
                await _reply_title(
                    db, ReferenceScope(context, run.agent_id, run.conversation_id), sender_id
                )
                if sender_id is not None
                else None
            )
            if sender_id is None or title is None:
                # The original sender can no longer receive this reply. Retire its receipt
                # without opening the answering conversation's data or checkpoint.
                row.reply_state = "sent"
                await db.commit()
                continue
            if answer is None:
                target = await db.get(Conversation, run.conversation_id)
                if target is None:
                    continue
                answer = await _answer(db, run, target, context)
            receipt = await send_reply(
                db, row, run, answer, context, sender_id=sender_id, title=title
            )
            await db.commit()
        if receipt is not None:
            await after_send(sender_id, receipt)


async def reply_after_run(run_id: uuid.UUID, context: OrgContext) -> None:
    """Best effort right after a run's terminal commit; recovery covers the rest."""
    if not settings.inbox_agent_sources_enabled:
        return
    try:
        await reply_for_run(run_id, context)
    except Exception:  # noqa: BLE001 - the queue recovery sends what is still owed
        logger.warning("conversation reply deferred run_id=%s", run_id, exc_info=True)


_RECOVERY_BATCH = 256
_scan_after: uuid.UUID | None = None


async def recover_replies() -> None:
    """Send the replies of runs that ended without a worker to send them."""
    if not settings.inbox_agent_sources_enabled:
        return
    # Requests may be bound directly to a run or reach it through a rolled-over steer.
    # Resolve approval descendants before taking a page: live or interrupted requests
    # cannot monopolize the scan and hide terminal runs indefinitely.
    run, item, steer = ConversationRun, ConversationRunInput, ConversationRunSteer
    started = select(item.run_id, item.conversation_id).where(item.reply_state == "expected")
    given = select(steer.run_id, steer.conversation_id).where(
        steer.reply_state == "expected", steer.status == "applied"
    )
    rolled = (
        select(item.run_id, item.conversation_id)
        .join(steer, steer.queued_input_id == item.id)
        .where(
            steer.reply_state == "expected",
            steer.status == "queued",
            steer.conversation_id == item.conversation_id,
        )
    )
    requests = started.union(given, rolled).subquery()
    columns = (run.id, run.conversation_id, run.status)
    runs = (
        select(*columns)
        .where(run.id == requests.c.run_id, run.conversation_id == requests.c.conversation_id)
        .cte(recursive=True)
    )
    runs = runs.union(
        select(*columns).where(
            runs.c.status == "interrupted",
            run.source == "resume",
            run.parent_run_id == runs.c.id,
            run.conversation_id == runs.c.conversation_id,
        )
    )
    ready = (
        select(runs.c.id, Conversation.user_id, Conversation.org_id, Conversation.tenant_id)
        .join(Conversation, Conversation.id == runs.c.conversation_id)
        .where(runs.c.status.in_(_ENDED), Conversation.source == "ui")
        .order_by(runs.c.id)
        .limit(_RECOVERY_BATCH)
    )
    global _scan_after  # noqa: PLW0603 - each scheduler resumes its bounded scan
    if _scan_after is not None:
        ready = ready.where(runs.c.id > _scan_after)
    async with platform_session("scheduler.conversation_replies", maker=async_session) as db:
        owed = (await db.execute(ready)).all()
    _scan_after = owed[-1][0] if len(owed) == _RECOVERY_BATCH else None
    for run_id, user_id, org_id, tenant_id in owed:
        context = OrgContext(org_id=org_id, tenant_id=tenant_id, user_id=user_id)
        try:
            await reply_for_run(run_id, context)
        except Exception:  # noqa: BLE001 - one conversation must not stop the others
            logger.exception("conversation reply recovery failed run_id=%s", run_id)
