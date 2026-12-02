"""Durable user instructions for the next model boundary of a running chat.

Writers flush into the caller's transaction. The conversation lock serializes
request IDs and sequences with terminal reconciliation and goal transitions.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import takewhile
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from app.agent_runtime.memory_paths import origin_run
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_scope import load_private_conversation
from app.authz.conversation_steer_scope import (
    steer_owned_by,
    steer_queue_input_scope,
    steer_queue_successor_scope,
    steer_run_actor_scope,
)
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_many, lock_query
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.scoping import private_scope_predicate
from app.chat_recovery.fence import RunOwnershipLost, current_run_fence, fence_for_run
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_runs.sources import INBOX_DELIVERY, PARENT_INSTRUCTION, USER_STEER
from app.feature_settings import CHAT_STEER, effective_setting
from app.guardrails.pinning import admission_policy_for_run
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.schemas.chat_resource_context import ChatResourceContextRequest
from app.schemas.conversation_run_steer import (
    ConversationRunSteerCreate,
    ConversationRunSteerResponse,
)
from app.services import conversation_run_service
from app.services import steer_inputs as steer_inputs_module
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_run_queue_mutations import (
    lock_owned_conversation,
    require_queue_executable,
)
from app.services.conversation_run_queue_payload import matches_refused_text
from app.services.conversation_run_queue_persistence import InputSender
from app.services.conversation_run_steer_events import RunSteerReceiptFeed
from app.services.conversation_steer_approval import pending_approval_batch, resumed_approval_batch
from app.services.run_feature_settings import run_feature


@dataclass(frozen=True, slots=True)
class SteerWatermarks:
    latest_received: int
    latest_applied: int
    has_unresolved: bool


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Conversation run not found")


def _conflict(code: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code})


def _require_steer_admission(run: ConversationRun, context: OrgContext) -> None:
    # An unchecked steer cannot enter a run whose ordinary web turn was inspected.
    policy = admission_policy_for_run(run.metadata_json, context.tenant_id)
    if policy is not None and policy.mode != "off":
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)


async def lock_steer_conversation(
    db: AsyncSession, conversation_id: UUID, context: OrgContext, *, job_child: bool = False
) -> UUID:
    """Lock the conversation an instruction is for and return its agent.

    ``job_child``: an independent job's own conversation is acceptable. Only an agent's
    input reaches one (``app.conversation_runs.inbox``); what a user types never does.
    """
    # Check the relation before the canonical execution gate locks the agent and conversation.
    candidate = await db.scalar(
        select(Conversation.agent_id).where(
            Conversation.id == conversation_id, private_scope_predicate(Conversation, context)
        )
    )
    if candidate is None:
        raise _not_found()
    await require_agent_run(context, candidate)
    agent_id = await require_queue_executable(db, conversation_id, context)
    if agent_id != candidate:
        raise _not_found()
    conversation = await lock_owned_conversation(
        db, conversation_id=conversation_id, context=context
    )
    if conversation.source == INDEPENDENT_JOB_SOURCE and not job_child:
        raise _conflict("STEER_RUN_INACTIVE")
    return agent_id


async def _lock_target_run(
    db: AsyncSession, conversation_id: UUID, run_id: UUID, agent_id: UUID, context: OrgContext
) -> ConversationRun | None:
    # Caller already holds the private parent. Unattributed legacy rows inherit the
    # parent's scope, but an explicit different owner, agent, or company cannot.
    return await lock_query(
        db,
        LockClass.RUN,
        select(ConversationRun)
        .where(
            ConversationRun.id == run_id,
            ConversationRun.conversation_id == conversation_id,
            ConversationRun.agent_id == agent_id,
            steer_run_actor_scope(context),
        )
        .with_for_update(of=ConversationRun)
        .execution_options(populate_existing=True),
    )


async def _waiting_for_approval(
    db: AsyncSession, run: ConversationRun, context: OrgContext
) -> bool:
    interrupted = await conversation_run_service.get_latest_interrupted_run(
        db, conversation_id=run.conversation_id, context=context
    )
    waiting = await db.scalar(
        select(ApprovalRequest.id)
        .where(
            ApprovalRequest.conversation_id == run.conversation_id,
            ApprovalRequest.tenant_id == context.tenant_id,
            ApprovalRequest.status == "pending",
            ApprovalRequest.kind == "tool",
        )
        .limit(1)
    )
    return bool(interrupted or waiting)


async def _require_chat_origin(db: AsyncSession, run: ConversationRun, context: OrgContext) -> None:
    first = await origin_run(db, run)
    profile = await db.scalar(select(Agent.runtime_profile).where(Agent.id == run.agent_id))
    if (
        profile != "standard"
        or first is None
        or first.conversation_id != run.conversation_id
        or first.user_id != context.user_id
        or first.run_source not in (None, "CHAT")
        or first.source not in ("chat", "start", "edit", "regenerate")
    ):
        raise _conflict("STEER_RUN_INACTIVE")


async def _require_steerable(db: AsyncSession, run: ConversationRun, context: OrgContext) -> None:
    """The run may be given an instruction at its next model call."""
    if await _waiting_for_approval(db, run, context):
        raise _conflict("STEER_APPROVAL_PENDING")
    if not run.is_active or run.status not in ("queued", "running") or run.cancel_requested_at:
        raise _conflict("STEER_RUN_INACTIVE")
    await _require_chat_origin(db, run, context)


async def _admission_status(
    db: AsyncSession, run: ConversationRun, context: OrgContext
) -> tuple[str, list[str]]:
    """``pending`` for a working run, ``held`` for one that waits for the user's approval.

    A held instruction is not part of the approval: it stays with the stopped run and moves
    to the run that resumes it (``release_held_steers``). Only this run's own approval holds
    it; an older approval the user walked away from still refuses, as it refuses delivery.
    """
    if run_feature(run, CHAT_STEER) is False:
        raise _conflict("STEER_RUN_INACTIVE")
    working = run.is_active and run.status in ("queued", "running") and not run.cancel_requested_at
    if working:
        batch = await pending_approval_batch(db, run)
        if not batch and await _waiting_for_approval(db, run, context):
            raise _conflict("STEER_APPROVAL_PENDING")
    else:
        latest = await conversation_run_service.latest_run_for_conversation(
            db, conversation_id=run.conversation_id, context=context
        )
        if run.status != "interrupted" or latest is None or latest.id != run.id:
            raise _conflict("STEER_RUN_INACTIVE")
        batch = await pending_approval_batch(db, run)
        if not batch:
            raise _conflict("STEER_RUN_INACTIVE")
    await _require_chat_origin(db, run, context)
    return ("held" if batch else "pending"), batch


_UNDECIDED: ContextVar[bool] = ContextVar("moldy_resume_without_decision", default=False)


class resuming_without_decision:  # noqa: N801 - used as ``with resuming_without_decision():``
    """A resume nobody decided (an expired approval): what was held is not applied by it."""

    def __enter__(self) -> None:
        self._token = _UNDECIDED.set(True)

    def __exit__(self, *_: object) -> None:
        _UNDECIDED.reset(self._token)


async def _resumed_from(db: AsyncSession, run_id: UUID, ancestor_id: UUID) -> bool:
    """Whether ``run_id`` continues ``ancestor_id`` through resumes."""
    run = ConversationRun
    parents = (
        select(run.parent_run_id.label("id"))
        .where(run.id == run_id, run.source == "resume")
        .cte("resumed_ancestors", recursive=True)
    )
    parents = parents.union(
        select(run.parent_run_id)
        .join(parents, run.id == parents.c.id)
        .where(run.source == "resume")
    )
    return (
        await db.scalar(select(parents.c.id).where(parents.c.id == ancestor_id).limit(1))
        is not None
    )


async def release_held_steers(
    db: AsyncSession,
    *,
    conversation: Conversation,
    run: ConversationRun,
    interrupted_parent: ConversationRun | None,
) -> None:
    """Settle instructions held during an approval when the conversation's next run starts.

    The run that resumes the stopped one takes them, on the branch they were written for.
    Anything else that starts instead (a new message, another branch) leaves them for the
    user to review: they were written about work that did not continue.
    """
    # The caller holds the conversation lock every admission and claim takes first, so the
    # rows cannot change underneath; no further row lock is taken here.
    waiting = ConversationRunSteer.conversation_id == conversation.id
    typed = run_feature(run, CHAT_STEER) is not False
    from_agents = run_feature(run, INBOX_DELIVERY) is True
    if interrupted_parent is not None and not _UNDECIDED.get() and (typed or from_agents):
        branch = conversation.active_branch_checkpoint_id
        batch = resumed_approval_batch(run)
        receipts = list(
            await db.scalars(
                select(ConversationRunSteer)
                .where(
                    waiting,
                    ConversationRunSteer.status.in_(("held", "pending")),
                    ConversationRunSteer.delivery_started_at.is_(None),
                    ConversationRunSteer.run_id == interrupted_parent.id,
                    steer_owned_by(run.user_id),
                    ConversationRunSteer.source_branch_checkpoint_id == branch,
                )
                .execution_options(populate_existing=True)
            )
        )
        # Approvals are claimed immediately after child creation. At this boundary the
        # original batch must still be open, including when an AG-UI rejection abandons
        # an expired sibling. A retired decision only leaves its instructions for review.
        live_batch = await pending_approval_batch(db, interrupted_parent) if receipts else []
        for receipt in receipts:
            if not batch or live_batch != batch:
                continue
            if not (typed if receipt.source == USER_STEER else from_agents):
                continue
            if receipt.status == "held" and (
                receipt.approval_run_id != interrupted_parent.id
                or receipt.approval_interrupt_ids != batch
            ):
                continue
            receipt.approval_run_id = interrupted_parent.id
            receipt.approval_interrupt_ids = batch or None
            receipt.run_id = run.id
            receipt.status = "pending"
        await db.flush()
    left = ConversationRunSteer.status == "held"
    if interrupted_parent is not None:
        # Nothing the stopped run had not yet been given follows a resume it did not move to.
        left = or_(
            left,
            and_(
                ConversationRunSteer.status == "pending",
                ConversationRunSteer.delivery_started_at.is_(None),
                ConversationRunSteer.run_id == interrupted_parent.id,
            ),
        )
    # A user's abandoned instruction keeps its approval evidence for review. An agent's
    # unclaimed instruction returns to pending for terminal rollover, including when the
    # installation stopped accepting new agent inputs after this receipt was stored.
    user_instruction = ConversationRunSteer.source == USER_STEER
    await db.execute(
        update(ConversationRunSteer)
        .where(
            waiting, left, or_(user_instruction, ConversationRunSteer.delivery_started_at.is_(None))
        )
        .values(
            status=case((user_instruction, "needs_review"), else_="pending"),
            approval_run_id=case((user_instruction, ConversationRunSteer.approval_run_id)),
            approval_interrupt_ids=case(
                (user_instruction, ConversationRunSteer.approval_interrupt_ids)
            ),
        )
        .execution_options(synchronize_session=False)
    )


async def review_held_steers(db: AsyncSession, run_id: UUID | None, interrupt_id: str) -> None:
    """An approval ended without the user's decision: nothing held for it applies on its own."""
    if run_id is None:
        return
    held = (
        await db.execute(
            select(
                ConversationRunSteer.id,
                ConversationRunSteer.approval_interrupt_ids,
                ConversationRunSteer.source,
            ).where(ConversationRunSteer.run_id == run_id, ConversationRunSteer.status == "held")
        )
    ).all()
    affected = [(key, source) for key, batch, source in held if not batch or interrupt_id in batch]
    for typed, status in ((True, "needs_review"), (False, "pending")):
        # An agent's input goes back to waiting: the terminal rollover queues it.
        keys = [key for key, source in affected if (source == USER_STEER) is typed]
        if keys:
            await db.execute(
                update(ConversationRunSteer)
                .where(
                    ConversationRunSteer.id.in_(keys),
                    ConversationRunSteer.run_id == run_id,
                    ConversationRunSteer.status == "held",
                )
                .values(status=status)
                .execution_options(synchronize_session=False)
            )


async def submit_user_steer(
    db: AsyncSession,
    conversation_id: UUID,
    run_id: UUID,
    context: OrgContext,
    payload: ConversationRunSteerCreate,
) -> ConversationRunSteerResponse:
    from app.conversation_runs.inbox import UserSteer, admit_inbox_post

    resources = None
    if payload.resource_context:
        try:
            resources = ChatResourceContextRequest.model_validate(
                {"resources": payload.resource_context}
            )
        except ValidationError as exc:
            raise HTTPException(422, "Invalid resource context") from exc
    posted = await admit_inbox_post(
        db,
        UserSteer(
            conversation_id=conversation_id,
            run_id=run_id,
            context=context,
            client_request_id=payload.client_request_id,
            text=payload.text,
            queue_if_completed=payload.queue_if_completed,
            check_current_policy=True,
            attachment_ids=tuple(item.id for item in payload.attachments),
            resources=resources,
        ),
    )
    receipt = ConversationRunSteerResponse.model_validate(posted.given)
    await db.commit()
    if receipt.status == "queued" and payload.queue_if_completed:
        from app.services.conversation_run_queue_worker import dispatch_next_for_conversation

        await dispatch_next_for_conversation(conversation_id)
    return receipt


async def admit_steer(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    run_id: UUID,
    context: OrgContext,
    client_request_id: UUID,
    text: str,
    queue_if_completed: bool = False,
    check_current_policy: bool = False,
    attachment_ids: Sequence[UUID] = (),
    resources: ChatResourceContextRequest | None = None,
    queued_extras: steer_inputs_module.SteerExtras | None = None,
) -> ConversationRunSteer:
    """Return the original receipt on retry even after its run ends."""
    steer_inputs = steer_inputs_module
    text = text.strip()
    if not 1 <= len(text) <= 12000 or "\x00" in text:
        raise HTTPException(status_code=422, detail="Steer text must contain 1 to 12000 characters")
    agent_id = await lock_steer_conversation(db, conversation_id, context)
    conversation = await lock_owned_conversation(
        db, conversation_id=conversation_id, context=context
    )
    run = await _lock_target_run(db, conversation_id, run_id, agent_id, context)
    if run is None:
        raise _not_found()
    _require_steer_admission(run, context)

    existing = await db.scalar(
        select(ConversationRunSteer).where(
            ConversationRunSteer.conversation_id == conversation_id,
            ConversationRunSteer.client_request_id == client_request_id,
            private_scope_predicate(ConversationRunSteer, context),
        )
    )
    if existing is not None:
        # A held instruction moves to the run that resumes the one it was sent to.
        same_run = existing.run_id == run_id or await _resumed_from(db, existing.run_id, run_id)
        same_text = (
            matches_refused_text(existing.id, existing.refused_text_digest, text)
            if existing.refused_text_digest
            else existing.text == text
        )
        if queued_extras is not None:
            same_extras = (
                steer_inputs.SteerExtras(
                    existing.attachment_ids or [],
                    existing.image_description_admission,
                    existing.resource_context,
                )
                == queued_extras
            )
        else:
            same_extras = list(existing.attachment_ids or []) == [
                str(item) for item in dict.fromkeys(attachment_ids)
            ] and steer_inputs.same_references(existing.resource_context, resources)
        same_completion_choice = (
            existing.queue_if_completed is None or existing.queue_if_completed == queue_if_completed
        )
        if not same_run or not same_text or not same_extras or not same_completion_choice:
            raise _conflict("STEER_IDEMPOTENCY_CONFLICT")
        return existing
    if (
        check_current_policy
        and (await effective_setting(db, CHAT_STEER, context)).value is not True
    ):
        raise HTTPException(status_code=404, detail="Run steering is disabled")
    late = queue_if_completed and not run.is_active and run.status == "completed"
    if late:
        # Only a raced submission for the latest completed work may become the next turn.
        latest = await conversation_run_service.latest_run_for_conversation(
            db, conversation_id=conversation_id, context=context
        )
        if latest is None or latest.id != run_id:
            raise _conflict("STEER_RUN_INACTIVE")
        await _require_chat_origin(db, run, context)
    status, batch = ("pending", []) if late else await _admission_status(db, run, context)
    if queued_extras is not None:
        await steer_inputs.authorize_queued_extras(
            db, ResourceContextScope(context, agent_id, conversation_id), queued_extras
        )
        extras = queued_extras
    else:
        extras = await steer_inputs.accept_extras(
            db,
            conversation_id=conversation_id,
            agent_id=agent_id,
            context=context,
            attachment_ids=attachment_ids,
            resources=resources,
        )
    last_sequence = await db.scalar(
        select(func.max(ConversationRunSteer.sequence)).where(
            ConversationRunSteer.conversation_id == conversation_id
        )
    )
    row = ConversationRunSteer(
        conversation_id=conversation_id,
        run_id=run_id,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        client_request_id=client_request_id,
        queue_if_completed=queue_if_completed,
        text=text,
        sequence=(last_sequence or 0) + 1,
        status=status,
        approval_run_id=run_id if batch else None,
        approval_interrupt_ids=batch or None,
        source_branch_checkpoint_id=conversation.active_branch_checkpoint_id,
        attachment_ids=extras.attachment_ids,
        image_description_admission=extras.image_description_admission,
        resource_context=extras.resource_context,
    )
    db.add(row)
    await db.flush()
    if late:
        from app.services.conversation_run_steer_rollover import queue_at_end

        await queue_at_end(db, row, context)
        await db.flush()
    return row


async def admit_agent_steer(
    db: AsyncSession,
    *,
    conversation: Conversation,
    context: OrgContext,
    source: str,
    text: str,
    client_request_id: UUID,
    delivery_key: str,
    sender: InputSender,
) -> ConversationRunSteer | None:
    """Give an agent's input to the run that is working or waits for the user's decision.

    ``None`` when no run can take it: the caller records it for the next run instead. The
    caller holds the conversation lock and has authorized the sender.

    A working run takes the input at its next model call. A run stopped for an approval
    keeps it (``held``) for the run that resumes it, as it keeps what the user typed:
    starting another run here would leave the approval without the run it belongs to.
    """
    agent_id = conversation.agent_id
    if agent_id is None:
        return None
    candidate = await conversation_run_service.get_active_run(
        db, conversation_id=conversation.id, context=context
    ) or await conversation_run_service.latest_run_for_conversation(
        db, conversation_id=conversation.id, context=context
    )
    if candidate is None:
        return None
    run = await _lock_target_run(db, conversation.id, candidate.id, agent_id, context)
    # A run accepted before agent input existed has no delivery point for it.
    if run is None or run_feature(run, INBOX_DELIVERY) is not True:
        return None
    working = run.is_active and run.status in ("queued", "running") and not run.cancel_requested_at
    if not working and (run.is_active or run.status != "interrupted"):
        return None
    batch = await pending_approval_batch(db, run)
    if not working and not batch:
        return None
    try:
        await _require_chat_origin(db, run, context)
    except HTTPException:
        return None
    _require_steer_admission(run, context)
    last_sequence = await db.scalar(
        select(func.max(ConversationRunSteer.sequence)).where(
            ConversationRunSteer.conversation_id == conversation.id
        )
    )
    row = ConversationRunSteer(
        conversation_id=conversation.id,
        run_id=run.id,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        client_request_id=client_request_id,
        text=text,
        source=source,
        sender_conversation_id=sender.conversation_id,
        sender_run_id=sender.run_id,
        sender_task_id=sender.task_id,
        delivery_key=delivery_key,
        sequence=(last_sequence or 0) + 1,
        status="held" if batch else "pending",
        approval_run_id=run.id if batch else None,
        approval_interrupt_ids=batch or None,
        source_branch_checkpoint_id=conversation.active_branch_checkpoint_id,
    )
    db.add(row)
    await db.flush()
    return row


async def list_steers(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    context: OrgContext,
    run_id: UUID | None = None,
    before_sequence: int | None = None,
    limit: int = 50,
) -> list[ConversationRunSteer]:
    conversation = await load_private_conversation(db, conversation_id, context)
    if conversation is None:
        raise _not_found()
    readable = await conversation_run_service.readable_conversation_run_ids(
        db, conversation, context
    )
    stmt = select(ConversationRunSteer).where(
        ConversationRunSteer.conversation_id == conversation_id,
        private_scope_predicate(ConversationRunSteer, context),
    )
    if readable is not None:
        if run_id is not None and run_id not in readable:
            raise _not_found()
        stmt = stmt.where(ConversationRunSteer.run_id.in_(readable))
    if run_id is not None:
        visible = await db.scalar(
            select(ConversationRun.id).where(
                ConversationRun.id == run_id,
                ConversationRun.conversation_id == conversation_id,
                steer_run_actor_scope(context),
            )
        )
        if visible is None:
            raise _not_found()
        stmt = stmt.where(ConversationRunSteer.run_id == run_id)
    if before_sequence is not None:
        stmt = stmt.where(ConversationRunSteer.sequence < before_sequence)
    rows = list(await db.scalars(stmt.order_by(ConversationRunSteer.sequence.desc()).limit(limit)))
    rows.reverse()
    return rows


def _require_worker_ownership(run: ConversationRun) -> None:
    # The caller already holds the scoped run row lock until its steer write commits.
    fence = current_run_fence()
    if fence is not None and fence_for_run(run) != fence:
        raise RunOwnershipLost("Chat run ownership has changed")


def _takes_now(row: ConversationRunSteer, attachments_ready: bool) -> bool:
    if not (row.attachment_ids or row.resource_context):
        return True
    if not settings.chat_steer_attachments_enabled:
        return False
    return attachments_ready or not row.attachment_ids


async def claim_steers_for_model(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    run_id: UUID,
    checkpointed_ids: Collection[UUID] = (),
    attachments_ready: bool = True,
) -> list[ConversationRunSteer]:
    """Claim fresh rows. A previous attempt with no checkpoint proof blocks later rows.

    A row with files or references is claimed only while this process allows them
    (``CHAT_STEER_ATTACHMENTS_ENABLED``) and, for files, only when the run expands them
    (``attachments_ready``). Otherwise it and every later row stay unclaimed, in order,
    and the run's end carries them to the next run, whose start handles them.
    """
    target = (
        ConversationRunSteer.conversation_id == conversation_id,
        ConversationRunSteer.run_id == run_id,
    )
    actor = (
        await db.execute(
            select(
                ConversationRunSteer.user_id,
                ConversationRunSteer.org_id,
                ConversationRunSteer.tenant_id,
            )
            .where(
                *target,
                ConversationRunSteer.status == "pending",
                ConversationRunSteer.delivery_started_at.is_(None),
            )
            .limit(1)
        )
    ).one_or_none()
    if actor is None:
        return []
    context = await resolve_private_actor(db, PrivateResourceActor(*actor))
    # This detached worker may have inherited the request's memo while the user still
    # had can_run. Recheck the relation for this model boundary.
    try:
        with fresh_run_decision_scope():
            agent_id = await lock_steer_conversation(db, conversation_id, context, job_child=True)
        run = await _lock_target_run(db, conversation_id, run_id, agent_id, context)
        if run is None or run.status != "running" or not run.is_active:
            return []
        _require_worker_ownership(run)
        await _require_steerable(db, run, context)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return []
    room = await lock_owned_conversation(db, conversation_id=conversation_id, context=context)
    # An independent job is given only what the agent that started it sends.
    job_room = room.source == INDEPENDENT_JOB_SOURCE
    rows = await lock_many(
        db,
        LockClass.STEER,
        select(ConversationRunSteer)
        .where(
            *target,
            ConversationRunSteer.status.in_(("pending", "needs_review")),
            private_scope_predicate(ConversationRunSteer, context),
            *((ConversationRunSteer.source == PARENT_INSTRUCTION,) if job_room else ()),
        )
        .order_by(ConversationRunSteer.sequence)
        .with_for_update()
        .execution_options(populate_existing=True),
    )
    proven = set(checkpointed_ids)
    if any(
        row.status == "needs_review"
        or (row.delivery_started_at is not None and row.id not in proven)
        for row in rows
    ):
        return []
    fresh = [row for row in rows if row.delivery_started_at is None and row.id not in proven]
    fresh = list(takewhile(lambda row: _takes_now(row, attachments_ready), fresh))
    now = utc_now_naive()
    for row in fresh:
        row.delivery_started_at = now
    await db.flush()
    return fresh


async def confirm_applied_steers(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    run_id: UUID,
    steer_ids: Collection[UUID],
) -> None:
    """Record only proven, previously claimed rows. A queued row cannot also be applied."""
    if not steer_ids:
        return
    scope = (
        await db.execute(
            select(Conversation.user_id, Conversation.org_id, Conversation.tenant_id)
            .where(Conversation.id == conversation_id)
            .with_for_update()
        )
    ).one_or_none()
    if scope is None:
        return
    context = OrgContext(user_id=scope.user_id, org_id=scope.org_id, tenant_id=scope.tenant_id)
    target = await db.scalar(
        select(ConversationRun)
        .where(
            ConversationRun.id == run_id,
            ConversationRun.conversation_id == conversation_id,
            steer_run_actor_scope(context),
        )
        .options(noload(ConversationRun.metrics))
        .with_for_update(of=ConversationRun)
        .execution_options(populate_existing=True)
    )
    if target is None:
        return
    _require_worker_ownership(target)
    # Settlement locks its rows directly: it holds no execution proof to extend.
    rows = await db.scalars(
        select(ConversationRunSteer)
        .where(
            ConversationRunSteer.conversation_id == conversation_id,
            ConversationRunSteer.run_id == run_id,
            private_scope_predicate(ConversationRunSteer, context),
            ConversationRunSteer.id.in_(steer_ids),
            ConversationRunSteer.delivery_started_at.is_not(None),
            ConversationRunSteer.status.in_(("pending", "needs_review")),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = utc_now_naive()
    for row in rows:
        row.applied_at = now
        row.status = "applied"
    await db.flush()


async def get_conversation_steer_watermarks(
    db: AsyncSession, conversation_id: UUID, *, after_sequence: int = 0
) -> SteerWatermarks:
    """Check the contiguous delivery prefix after the caller's accepted goal baseline."""
    receipt = ConversationRunSteer
    queued = ConversationRunInput
    run = ConversationRun
    latest = (
        await db.scalar(
            select(func.max(receipt.sequence)).where(
                receipt.conversation_id == conversation_id, receipt.source == USER_STEER
            )
        )
        or 0
    )
    # Directly applied receipts already have a durable model checkpoint. Only pending
    # receipts and rollovers require inspection. Page the mutable queue payloads by
    # sequence so an old conversation never loads its entire instruction text history.
    outstanding = (
        select(
            receipt.sequence,
            receipt.status,
            receipt.text,
            receipt.attachment_ids.label("steer_attachment_ids"),
            receipt.image_description_admission.label("steer_image_admission"),
            receipt.resource_context,
            receipt.user_id,
            receipt.org_id,
            receipt.tenant_id,
            queued.id.label("input_id"),
            queued.input_payload,
            queued.attachment_ids,
            queued.image_description_admission,
            run.id.label("successor_id"),
            run.status.label("successor_status"),
            run.agent_id,
            run.metadata_json,
        )
        .select_from(receipt)
        .outerjoin(
            queued,
            and_(
                steer_queue_input_scope(),
                queued.status == "claimed",
                queued.source.in_(("chat", "steer")),
            ),
        )
        .outerjoin(
            run,
            and_(
                steer_queue_successor_scope(),
                run.source == "chat",
            ),
        )
        .where(
            receipt.conversation_id == conversation_id,
            receipt.sequence <= latest,
            receipt.status != "applied",
            # A goal follows what its owner typed, not what an agent sent.
            receipt.source == USER_STEER,
        )
        .order_by(receipt.sequence)
    )
    cursor = after_sequence
    while cursor < latest:
        rows = (await db.execute(outstanding.where(receipt.sequence > cursor).limit(32))).all()
        if not rows:
            break
        for row in rows:
            # A queued input can be edited or canceled by its owner. The successor
            # must have claimed the exact message; a later unrelated success is no proof.
            bound = (
                row.status == "queued"
                and row.successor_id is not None
                and row.input_payload
                == steer_inputs_module.rollover_payload(row.text, row.resource_context)
                and row.attachment_ids == list(row.steer_attachment_ids or [])
                and row.image_description_admission == row.steer_image_admission
                and isinstance(row.metadata_json, dict)
                and row.metadata_json.get("queue_input_id") == str(row.input_id)
            )
            complete = bound and row.successor_status == "completed"
            if bound and row.successor_status == "interrupted":
                complete = await _completed_rollover_resume(
                    db,
                    conversation_id,
                    OrgContext(user_id=row.user_id, org_id=row.org_id, tenant_id=row.tenant_id),
                    row.agent_id,
                    row.successor_id,
                )
            if not complete:
                return SteerWatermarks(latest, row.sequence - 1, True)
            cursor = row.sequence
    return SteerWatermarks(latest, latest, False)


async def _completed_rollover_resume(
    db: AsyncSession,
    conversation_id: UUID,
    context: OrgContext,
    agent_id: UUID,
    successor_id: UUID,
) -> bool:
    """The approved continuation must descend from this exact queued run."""
    run = ConversationRun
    chain = (
        select(run.id, run.parent_run_id, run.status, run.tenant_id, run.org_id)
        .where(run.id == successor_id)
        .cte("rollover_resumes", recursive=True)
    )
    chain = chain.union(
        select(run.id, run.parent_run_id, run.status, run.tenant_id, run.org_id)
        .join(chain, run.parent_run_id == chain.c.id)
        .where(
            chain.c.status == "interrupted",
            run.source == "resume",
            run.conversation_id == conversation_id,
            private_scope_predicate(run, context),
            run.agent_id == agent_id,
            run.tenant_id == chain.c.tenant_id,
            run.org_id == chain.c.org_id,
        )
    )
    # More than one resume for a predecessor is ambiguous, even if one completed.
    rows = (
        await db.execute(
            select(chain.c.parent_run_id, chain.c.status).where(chain.c.id != successor_id)
        )
    ).all()
    return len(rows) == len({row.parent_run_id for row in rows}) and any(
        row.status == "completed" for row in rows
    )


async def stage_steer_extras(
    db: AsyncSession,
    rows: Sequence[ConversationRunSteer],
    *,
    run_id: UUID,
    conversation_id: UUID,
    model_id: str | None,
    message_ids: dict[UUID, str],
) -> dict[UUID, steer_inputs_module.StagedExtras]:
    """Attachments and references of claimed rows, prepared as at a run's start."""
    carrying = [row for row in rows if row.attachment_ids or row.resource_context]
    if not carrying:
        return {}
    first = carrying[0]
    context = OrgContext(user_id=first.user_id, org_id=first.org_id, tenant_id=first.tenant_id)
    agent_id = await db.scalar(
        select(ConversationRun.agent_id).where(
            ConversationRun.id == run_id, ConversationRun.conversation_id == conversation_id
        )
    )
    if agent_id is None:
        return {}
    return await steer_inputs_module.stage_extras(
        db,
        carrying,
        run_id=run_id,
        conversation_id=conversation_id,
        agent_id=agent_id,
        context=context,
        model_id=model_id,
        message_ids=message_ids,
    )


class ConversationSteerStore:
    claim = staticmethod(claim_steers_for_model)
    stage = staticmethod(stage_steer_extras)
    confirm = staticmethod(confirm_applied_steers)
    receipt_feed = staticmethod(RunSteerReceiptFeed.for_chat)


CONVERSATION_STEERS = ConversationSteerStore()
