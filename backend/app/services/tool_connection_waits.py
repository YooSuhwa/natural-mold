"""Read, check and cancel a chat request held until its tool connection is in place (2-5, 2-7).

Lock order (2-5): a path that holds both the conversation execution lock and a wait row
takes the conversation lock first. ``request_checks`` touches wait rows only.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from fastapi import HTTPException
from sqlalchemy import ColumnElement, Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.tool_connection_wait_scope import owned_wait_predicate
from app.credentials import connection_requirements as requirements
from app.exceptions import AppError, NotFoundError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import (
    ACTIVE,
    ToolConnectionWait,
    ToolConnectionWaitCredential,
)
from app.models.user import User
from app.schemas.tool_connection_wait import ToolConnectionWaitResponse
from app.services.ag_ui_read_target import conversation_output_policy
from app.services.connection_publish import config_viewable_for
from app.services.conversation_gate_queue_display import _complete_input_text
from app.services.conversation_run_queue_mutations import delete_pending_input
from app.services.tool_connection_wait_store import set_requirements

logger = logging.getLogger(__name__)

SNAPSHOT_WINDOW: Final = timedelta(hours=24)
ROLLED_BACK: Final = "rolled_back"
CANCEL_UNAVAILABLE_CODE: Final = "TOOL_CONNECTION_WAIT_CHECKPOINT_CANCEL_UNAVAILABLE"
"""The server cannot cancel a checkpoint wait's run: nothing changed, and the run's card
cancels it with its own answer (2-A21)."""


def wait_not_found() -> NotFoundError:
    return NotFoundError("TOOL_CONNECTION_WAIT_NOT_FOUND", "Tool connection wait not found")


def cancel_unavailable(*, retryable: bool = True) -> AppError:
    """The interrupted run's checkpoint could not be read (503, try again), or its pending
    interrupts do not take the cancel answer (409): nothing changed."""
    return AppError(
        CANCEL_UNAVAILABLE_CODE,
        "The interrupted run cannot be canceled right now",
        503 if retryable else 409,
        details={"retryable": retryable},
    )


def _viewer_waits(
    context: OrgContext, conversation_id: uuid.UUID
) -> Select[tuple[ToolConnectionWait]]:
    """The viewer's own waits on the conversation, without rolled-back ones."""
    return select(ToolConnectionWait).where(
        ToolConnectionWait.conversation_id == conversation_id,
        owned_wait_predicate(context.user_id, context.org_id),
        ToolConnectionWait.tenant_id == context.tenant_id,
        or_(
            ToolConnectionWait.continuation.is_(None),
            ToolConnectionWait.continuation != ROLLED_BACK,
        ),
    )


async def owned_wait(
    db: AsyncSession, context: OrgContext, conversation_id: uuid.UUID, wait_id: uuid.UUID
) -> tuple[Conversation, ToolConnectionWait]:
    """Re-check conversation read access, then the caller's own wait; 404 otherwise."""
    conversation = await require_private_conversation(db, conversation_id, context)
    wait = await db.scalar(
        _viewer_waits(context, conversation_id)
        .where(ToolConnectionWait.id == wait_id)
        .execution_options(populate_existing=True, autoflush=False)
    )
    if wait is None:
        raise wait_not_found()
    return conversation, wait


def public_requirements(
    items: object, context: OrgContext, *, can_view_config: requirements.ConfigVisibility
) -> list[dict[str, Any]]:
    return [
        requirements.to_public(
            item, viewer_user_id=context.user_id, can_view_config=can_view_config
        )
        for item in (items if isinstance(items, list) else ())
        if isinstance(item, Mapping)
    ]


def _returns_text(wait: ToolConnectionWait) -> bool:
    """The card puts the sent text back: an input wait that expired or was canceled, or a
    superseded retry wait (2-A22). A retry wait the user's own retry ended has
    ``retry_submitted``; that retry carries the text on, so nothing comes back (2-A20h)."""
    return (wait.target_kind == "input" and wait.status in ("expired", "canceled")) or (
        wait.target_kind == "retry"
        and wait.status == "superseded"
        and wait.continuation != "retry_submitted"
    )


async def _input_text(
    db: AsyncSession, conversation: Conversation, wait: ToolConnectionWait
) -> str | None:
    """The sent text, for the card to put back."""
    if wait.input_id is None or not _returns_text(wait):
        return None
    payload = await db.scalar(
        select(ConversationRunInput.input_payload).where(
            ConversationRunInput.id == wait.input_id,
            ConversationRunInput.conversation_id == conversation.id,
        )
    )
    return _complete_input_text(payload) if payload is not None else None


async def wait_response(
    db: AsyncSession, context: OrgContext, conversation: Conversation, wait: ToolConnectionWait
) -> ToolConnectionWaitResponse:
    """The card's view of one wait. A protected conversation shows neither the sent text
    nor the requirements, as its snapshot leaves out connection data."""
    policy = await conversation_output_policy(db, conversation, context)
    protected = policy is not None and policy.mode != "off"
    viewable = (
        await config_viewable_for(db, context, conversation.agent_id)
        if wait.requirements and not protected
        else False
    )
    return ToolConnectionWaitResponse(
        wait_id=wait.id,
        target_kind=wait.target_kind,
        status=wait.status,
        continuation=wait.continuation,
        last_outcome=wait.last_outcome,
        continuation_run_id=wait.continuation_run_id,
        requirements=(
            []
            if protected
            else public_requirements(wait.requirements, context, can_view_config=viewable)
        ),
        expires_at=wait.expires_at,
        input_text=None if protected else await _input_text(db, conversation, wait),
        check_requested=wait.check_seq > 0,
    )


async def input_connection_wait(
    db: AsyncSession, context: OrgContext, conversation_id: uuid.UUID, input_id: uuid.UUID
) -> dict[str, Any] | None:
    """2-2: the caller's active wait on a start input as the start answer carries it,
    ``{"waitId", "requirements"}`` with the card's requirements (``wait_response``).
    ``None`` when the input has no active wait, so a resend gets today's answer once
    its wait has finished (2-A15)."""
    wait = await db.scalar(
        _viewer_waits(context, conversation_id)
        .where(
            ToolConnectionWait.target_kind == "input",
            ToolConnectionWait.input_id == input_id,
            ToolConnectionWait.status.in_(ACTIVE),
        )
        .execution_options(populate_existing=True, autoflush=False)
    )
    if wait is None:
        return None
    conversation = await require_private_conversation(db, conversation_id, context)
    view = await wait_response(db, context, conversation, wait)
    return {"waitId": str(wait.id), "requirements": view.requirements}


async def request_checks(
    db: AsyncSession, wait_ids: Collection[uuid.UUID]
) -> list[ToolConnectionWait]:
    """Ask the check job to look at these waits again (2-5); rows locked in id order.

    Finished waits do not change. ``continuing`` keeps its ``available_at`` so the
    60-second spacing between submissions holds (2-A20e).
    """
    if not wait_ids:
        return []
    waits = list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(ToolConnectionWait.id.in_(wait_ids), ToolConnectionWait.status.in_(ACTIVE))
            .order_by(ToolConnectionWait.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    now = utc_now_naive()
    for wait in waits:
        wait.check_seq += 1
        wait.transient_streak = 0
        if wait.status == "waiting":
            wait.status = "verifying"
        if wait.status == "verifying":
            wait.available_at = now
    await db.flush()
    return waits


async def request_checks_after_change(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    credential_id: uuid.UUID | None,
    user_id: uuid.UUID | None = None,
    org_id: uuid.UUID | None = None,
) -> None:
    """D6: after a credential change has committed, ask for a check of the active waits it
    may resolve: the changing user's own (``user_id`` in ``org_id``) and those whose
    requirements name ``credential_id``. A short transaction of its own; a failure is only
    logged, so the credential response stays a success (the card's check or the next
    change wakes the wait). The conditions are explicit even in a scoped session."""
    targets: list[ColumnElement[bool]] = []
    if user_id is not None and org_id is not None:
        targets.append(owned_wait_predicate(user_id, org_id))
    if credential_id is not None:
        targets.append(
            ToolConnectionWait.id.in_(
                select(ToolConnectionWaitCredential.wait_id).where(
                    ToolConnectionWaitCredential.tenant_id == tenant_id,
                    ToolConnectionWaitCredential.credential_id == credential_id,
                )
            )
        )
    if not targets:
        return
    try:
        ids = await db.scalars(
            select(ToolConnectionWait.id).where(
                ToolConnectionWait.tenant_id == tenant_id,
                ToolConnectionWait.status.in_(ACTIVE),
                or_(*targets),
            )
        )
        await request_checks(db, set(ids))
        await db.commit()
    except Exception as error:
        logger.warning(
            "tool connection check request failed credential_id=%s: %s",
            credential_id,
            type(error).__name__,
        )
        try:
            await db.rollback()
        except Exception:
            logger.warning("tool connection check request rollback failed", exc_info=True)


def _owner_items(items: object) -> list[dict[str, Any]]:
    """Owner-repair requirements naming the owner's credential, not yet notified."""
    found = []
    for item in items if isinstance(items, list) else ():
        connect = item.get("connect") if isinstance(item, Mapping) else None
        if (
            isinstance(connect, Mapping)
            and item.get("reason") == "owner_repair"
            and connect.get("credential_id")
            and not connect.get("owner_notified")
        ):
            found.append(dict(item))
    return found


async def notify_wait_owners(db: AsyncSession, wait_id: uuid.UUID) -> list[str]:
    """2-6: after the transaction that created a wait has committed, tell the owners of its
    ``owner_repair`` connections (``connection.owner_needed``, merged per credential for 24
    hours). The run key is ``wait:<id>``, so one wait notifies once. Only the requirements
    whose owner got a notice are marked ``connect.owner_notified``, on the wait's current
    requirements under its row lock while it is active (a check job's change in between
    stays). Returns the notified credential ids; failures are logged, never raised."""
    from app.agent_runtime.runtime.connection_guard_items import notify_owner

    try:
        wait = await db.get(ToolConnectionWait, wait_id, populate_existing=True)
        if wait is None or wait.status not in ACTIVE:
            return []
        tenant_id = str(wait.tenant_id)
        owners = _owner_items(wait.requirements)
        await db.rollback()
        if not owners:
            return []
        items = [
            {
                "resource_type": (item.get("resource") or {}).get("type"),
                "resource_name": (item.get("resource") or {}).get("name"),
                "credential_id": str(item["connect"]["credential_id"]),
                "tool_names": item.get("tool_names") or [],
            }
            for item in owners
        ]
        notified = await notify_owner(
            items,
            run=f"wait:{wait_id}",
            tenants={item["credential_id"]: tenant_id for item in items},
        )
        if not notified:
            return []
        locked = await db.scalar(
            select(ToolConnectionWait)
            .where(ToolConnectionWait.id == wait_id, ToolConnectionWait.status.in_(ACTIVE))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked is None:
            await db.rollback()
            return notified
        current = [dict(item) for item in locked.requirements or [] if isinstance(item, Mapping)]
        for item in current:
            connect = item.get("connect")
            if (
                item.get("reason") == "owner_repair"
                and isinstance(connect, Mapping)
                and str(connect.get("credential_id")) in notified
            ):
                item["connect"] = {**connect, "owner_notified": True}
        await set_requirements(db, locked, current)
        await db.commit()
        return notified
    except Exception as error:
        logger.warning(
            "tool connection owner notice failed wait_id=%s: %s", wait_id, type(error).__name__
        )
        try:
            await db.rollback()
        except Exception:
            logger.warning("tool connection owner notice rollback failed", exc_info=True)
        return []


@dataclass(frozen=True, slots=True)
class CanceledWait:
    target_kind: str
    ended: bool
    """This call moved the wait from active to canceled."""
    executable: bool
    """The conversation lock was taken (the agent can still run the conversation)."""


async def _cancel_checkpoint_run(
    db: AsyncSession, context: OrgContext, conversation_id: uuid.UUID, wait_id: uuid.UUID
) -> CanceledWait | None:
    """3-A18: an active checkpoint wait's cancel ends its interrupted run the way the run's
    card does, with the cancel decision, sent by the server for the wait's user under the
    wait's run ID (``connection_run_id``, so the server's resume of the same wait and this
    cancel cannot both be admitted). The conversation execution lock comes first, before
    the checkpoint is read; the admission then ends the wait ``canceled`` in its
    transaction (``CancelingWait``), ``continuing`` included. Each auth slot is answered at
    the attempt the wait recorded and every other pending interrupt is cancelled.

    ``None`` when the run cannot be answered that way: the conversation cannot run any
    more, the run moved on, is protected or no longer waits at the slots' attempts, or
    another path ended the wait first; the caller then ends only the wait or answers with
    its current state. A checkpoint that could not be read (503), or a cancel the
    admission refuses for good (409, an approval that does not allow ``reject``), is
    refused with nothing changed (``cancel_unavailable``); other trouble that may pass
    is raised as it is."""
    from app.services import tool_connection_wait_worker as worker
    from app.services.ag_ui_pending_checkpoint import CheckpointUnavailable
    from app.services.ag_ui_server_submission import (
        CancelingWait,
        WaitNotContinuing,
        resume_command,
        submit_server_ag_ui_command,
    )
    from app.services.conversation_run_queue_worker_metadata import queue_current_user
    from app.services.tool_connection_wait_cleanup import lock_conversation_first

    wait = await db.scalar(
        select(ToolConnectionWait)
        .where(
            ToolConnectionWait.id == wait_id,
            ToolConnectionWait.conversation_id == conversation_id,
        )
        .execution_options(populate_existing=True)
    )
    if wait is None or wait.target_kind != "checkpoint" or wait.status not in ACTIVE:
        return None
    slots = [dict(slot) for slot in wait.slots or [] if isinstance(slot, Mapping)]
    run_id, user_id = wait.source_run_id, wait.user_id
    if not await lock_conversation_first(db, conversation_id, context):
        return None
    owner = await db.get(User, user_id)
    try:
        target = await worker.checkpoint_target(db, context, conversation_id, run_id, slots)
    except CheckpointUnavailable as error:
        await db.rollback()
        raise cancel_unavailable() from error
    if target is None or owner is None:
        return None
    conversation, _run, pending = target
    attempts = {str(slot.get("interrupt_id")): slot.get("attempt") for slot in slots}
    entries = [
        {
            "interruptId": item["id"],
            "status": "resolved",
            "payload": {
                "decisions": [
                    {"type": "respond", "message": "cancel", "attempt": attempts[item["id"]]}
                ]
            },
        }
        if item["id"] in attempts
        else {"interruptId": item["id"], "status": "cancelled"}
        for item in pending.interrupts
    ]
    try:
        await submit_server_ag_ui_command(
            db,
            context=context,
            user=queue_current_user(owner),
            conversation=conversation,
            run_input=resume_command(conversation_id, wait_id, entries),
            wait=CancelingWait(wait_id),
        )
    except WaitNotContinuing:
        return None
    except (AppError, HTTPException) as error:
        if not worker.permanent_refusal(error):
            raise
        logger.info(
            "tool connection checkpoint cancel refused wait_id=%s: %s",
            wait_id,
            getattr(error, "code", None) or type(error).__name__,
        )
        await db.rollback()
        raise cancel_unavailable(retryable=False) from error
    return CanceledWait("checkpoint", ended=True, executable=True)


async def cancel_wait(
    db: AsyncSession, *, context: OrgContext, conversation_id: uuid.UUID, wait_id: uuid.UUID
) -> CanceledWait:
    """Cancel an owned wait in the caller's transaction (2-7, data "API").

    The conversation execution lock comes first, so a ``continuing`` wait is canceled too
    and a submission that commits later rolls back on its lease check. An input wait also
    cancels its pending input through the input-cancel path. When the conversation cannot
    run any more (archived agent, 2-A20g) only the wait ends, without the conversation lock.

    An active checkpoint wait cancels its interrupted run first (``_cancel_checkpoint_run``,
    3-A18), which commits; when the run cannot be answered any more only the wait ends,
    and when it cannot be canceled now nothing changes (``cancel_unavailable``).
    An authorization outage is refused with nothing changed (503, ``authz_unavailable``).
    """
    from app.services.tool_connection_wait_cleanup import lock_conversation_first

    canceled = await _cancel_checkpoint_run(db, context, conversation_id, wait_id)
    if canceled is not None:
        return canceled
    executable = await lock_conversation_first(db, conversation_id, context)
    wait = await db.scalar(
        select(ToolConnectionWait)
        .where(
            ToolConnectionWait.id == wait_id,
            ToolConnectionWait.conversation_id == conversation_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if wait is None:
        raise wait_not_found()
    kind = wait.target_kind
    if wait.status not in ACTIVE:
        return CanceledWait(kind, ended=False, executable=executable)
    if executable and kind == "input" and wait.input_id is not None:
        queued = await db.scalar(
            select(ConversationRunInput)
            .where(ConversationRunInput.id == wait.input_id)
            .execution_options(populate_existing=True)
        )
        if queued is not None and queued.status == "pending":
            await delete_pending_input(
                db,
                conversation_id=conversation_id,
                input_id=queued.id,
                context=context,
                expected_revision=queued.revision,
            )
    wait.status = "canceled"
    from app.services.execution_contract.chat import end_retry

    await end_retry(db, wait)
    await db.flush()
    return CanceledWait(kind, ended=True, executable=executable)


async def snapshot_waits(
    db: AsyncSession, context: OrgContext, conversation_id: uuid.UUID
) -> list[ToolConnectionWait]:
    """The viewer's active waits and those finished within 24 hours (by ``updated_at``).

    A checkpoint wait ``released`` with ``awaiting_other_slots`` stays while its run is
    still interrupted without a resume, later than 24 hours too: the run's card registers
    the auth retry from it when the other answers are sent (3-2)."""
    since = utc_now_naive() - SNAPSHOT_WINDOW
    pending = and_(
        ToolConnectionWait.continuation == "awaiting_other_slots",
        select(ConversationRun.id)
        .where(
            ConversationRun.id == ToolConnectionWait.source_run_id,
            ConversationRun.status == "interrupted",
        )
        .exists(),
        ~select(ConversationRun.id)
        .where(
            ConversationRun.parent_run_id == ToolConnectionWait.source_run_id,
            ConversationRun.source == "resume",
        )
        .exists(),
    )
    return list(
        await db.scalars(
            _viewer_waits(context, conversation_id)
            .where(
                or_(
                    ToolConnectionWait.status.in_(ACTIVE),
                    ToolConnectionWait.updated_at >= since,
                    pending,
                )
            )
            .order_by(ToolConnectionWait.created_at, ToolConnectionWait.id)
        )
    )


def snapshot_item(
    wait: ToolConnectionWait, context: OrgContext, *, can_view_config: requirements.ConfigVisibility
) -> dict[str, Any]:
    return {
        "waitId": str(wait.id),
        "targetKind": wait.target_kind,
        "status": wait.status,
        "continuation": wait.continuation,
        "lastOutcome": wait.last_outcome,
        "sourceRunId": str(wait.source_run_id) if wait.source_run_id else None,
        "inputId": str(wait.input_id) if wait.input_id else None,
        "continuationRunId": str(wait.continuation_run_id) if wait.continuation_run_id else None,
        "requirements": public_requirements(
            wait.requirements, context, can_view_config=can_view_config
        ),
        "checkRequested": wait.check_seq > 0,
        "slots": [
            {
                "interruptId": slot["interrupt_id"],
                "authRequestId": (
                    slot["auth_request_id"]
                    if isinstance(slot.get("auth_request_id"), str)
                    else None
                ),
                "attempt": slot["attempt"],
            }
            for slot in wait.slots or []
            if isinstance(slot, Mapping)
            and isinstance(slot.get("interrupt_id"), str)
            and type(slot.get("attempt")) is int
        ],
    }


__all__ = [
    "CANCEL_UNAVAILABLE_CODE",
    "CanceledWait",
    "cancel_wait",
    "input_connection_wait",
    "notify_wait_owners",
    "owned_wait",
    "public_requirements",
    "request_checks",
    "request_checks_after_change",
    "snapshot_item",
    "snapshot_waits",
    "wait_not_found",
    "wait_response",
]
