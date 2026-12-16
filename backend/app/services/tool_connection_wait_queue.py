"""Hold a conversation queue behind the requests waiting for a tool connection (2-4, D11).

The claim order is (goal followup last, priority desc, position, created_at). The basis
is the first, in that order, of the inputs held by an active ``input`` or ``retry``
wait: the pending input itself, or the failed original input of a retry. The basis
and every input ordered at or after it stay in the queue; inputs ordered strictly
before it are claimed as usual. The rule reads the current order values, so a reorder
moves the basis of an input wait; the failed input of a retry wait is not pending, so a
reorder numbers the pending inputs after it. It applies whenever an active wait exists,
whatever the flags say.

An input ordered before the first target is ordered before every target, so the rule
is written as "no active wait has a target ordered at or before this input": the same
predicate serves the claim, the recovery scan and the interrupt decision.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Final

from sqlalchemy import ColumnElement, and_, case, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.org_context import OrgContext
from app.authz.tool_connection_wait_scope import owned_wait_predicate
from app.exceptions import ConflictError
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait
from app.schemas.tool_connection_wait import QueueConnectionWait

HOLDING_KINDS: Final = ("input", "retry")
WAITING_CODE: Final = "TOOL_CONNECTION_WAITING"


def _goal(row: type[ConversationRunInput]) -> ColumnElement[int]:
    return case((row.source == "goal_followup", 1), else_=0)


def ordered_before(
    row: type[ConversationRunInput], other: type[ConversationRunInput]
) -> ColumnElement[bool]:
    """``row`` is claimed strictly before ``other`` in the claim order."""
    return or_(
        _goal(row) < _goal(other),
        and_(
            _goal(row) == _goal(other),
            or_(
                row.priority > other.priority,
                and_(
                    row.priority == other.priority,
                    or_(
                        row.position < other.position,
                        and_(
                            row.position == other.position,
                            row.created_at < other.created_at,
                        ),
                    ),
                ),
            ),
        ),
    )


def held_input(row: type[ConversationRunInput] = ConversationRunInput) -> ColumnElement[bool]:
    """``row`` is the basis or ordered after it: it waits behind a connection wait."""
    target = aliased(ConversationRunInput)
    return exists().where(
        ToolConnectionWait.conversation_id == row.conversation_id,
        ToolConnectionWait.target_kind.in_(HOLDING_KINDS),
        ToolConnectionWait.status.in_(ACTIVE),
        target.id == ToolConnectionWait.input_id,
        or_(ToolConnectionWait.target_kind == "retry", target.status == "pending"),
        ~ordered_before(row, target),
    )


async def retry_basis_position(db: AsyncSession, conversation_id: uuid.UUID) -> int | None:
    """The last queue position of a failed input an active retry wait holds the queue from.

    A reorder numbers only the pending inputs; it starts after this position, so an input
    held behind the failed one stays behind it, and the retry keeps its place (2-4, 2-A9).
    """
    return await db.scalar(
        select(func.max(ConversationRunInput.position)).where(
            ConversationRunInput.id == ToolConnectionWait.input_id,
            ToolConnectionWait.conversation_id == conversation_id,
            ToolConnectionWait.target_kind == "retry",
            ToolConnectionWait.status.in_(ACTIVE),
        )
    )


async def is_held(db: AsyncSession, input_id: uuid.UUID) -> bool:
    return (
        await db.scalar(
            select(ConversationRunInput.id).where(ConversationRunInput.id == input_id, held_input())
        )
        is not None
    )


async def require_not_waiting(db: AsyncSession, input_id: uuid.UUID) -> None:
    """Refuse to promote or apply an input an active wait holds (2-A17)."""
    held = await db.scalar(
        select(ToolConnectionWait.id).where(
            ToolConnectionWait.input_id == input_id,
            ToolConnectionWait.target_kind.in_(HOLDING_KINDS),
            ToolConnectionWait.status.in_(ACTIVE),
        )
    )
    if held is not None:
        raise ConflictError(WAITING_CODE, "This input is waiting for a tool connection")


async def cancel_input_waits(db: AsyncSession, input_id: uuid.UUID) -> list[ToolConnectionWait]:
    """End the active waits on ``input_id``; the caller holds the conversation lock (2-5)."""
    waits = list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(
                ToolConnectionWait.input_id == input_id,
                ToolConnectionWait.target_kind.in_(HOLDING_KINDS),
                ToolConnectionWait.status.in_(ACTIVE),
            )
            .order_by(ToolConnectionWait.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for wait in waits:
        wait.status = "canceled"
    await db.flush()
    return waits


async def supersede_retry_waits(
    db: AsyncSession, context: OrgContext, input_id: uuid.UUID
) -> list[ToolConnectionWait]:
    """The user retries the failed input from its bubble (2-5, 2-A20h): the caller's active
    retry wait on the same failed run ends ``superseded``, so the new retry is not held
    behind it and the server's own retry is refused. The caller holds the conversation
    lock (2-5 lock order).

    ``continuation="retry_submitted"`` records that the user's retry carried the request
    on, so no tab or device reads the wait as pushed out by another request (no
    ``supersededRetry`` notice, no text put back, 2-7). The CHECKs allow it:
    ``ck_tool_conn_wait_released`` requires a continuation only for ``released``, and
    ``ck_tool_conn_wait_continuation`` allows ``retry_submitted``. ``continuation_input_id``
    and ``continuation_run_id`` stay empty, as ``_user_retry`` tells the server's retry
    input by ``continuation_input_id``. The marker is written in the retry's acceptance
    transaction, so a refused retry rolls it back with the supersede."""
    failed_run = (
        select(ConversationRunInput.run_id)
        .where(ConversationRunInput.id == input_id)
        .scalar_subquery()
    )
    waits = list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(
                ToolConnectionWait.target_kind == "retry",
                ToolConnectionWait.input_id == input_id,
                ToolConnectionWait.source_run_id == failed_run,
                ToolConnectionWait.status.in_(ACTIVE),
                ToolConnectionWait.tenant_id == context.tenant_id,
                owned_wait_predicate(context.user_id, context.org_id),
            )
            .order_by(ToolConnectionWait.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for wait in waits:
        wait.status = "superseded"
        wait.continuation = "retry_submitted"
        from app.services.execution_contract.chat import end_retry

        await end_retry(db, wait)
    await db.flush()
    return waits


async def supersede_answered_waits(
    db: AsyncSession, context: OrgContext, run_id: uuid.UUID, *, public_run_id: str
) -> list[ToolConnectionWait]:
    """The user answers an interrupted run's card directly (3-1, 3-A19): the caller's
    ``waiting``/``verifying`` checkpoint wait on that run ends ``superseded``, so the server
    resumes nothing after the answer. The caller holds the conversation lock (2-5 lock
    order). A ``continuing`` wait is left to its submission, which the changed attempt or
    the resumed run refuses, and the server's own command for a wait (its run ID is the
    wait's ``connection_run_id``) leaves that wait to the command."""
    from app.services.ag_ui_server_submission import connection_run_id

    waits = list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(
                ToolConnectionWait.target_kind == "checkpoint",
                ToolConnectionWait.source_run_id == run_id,
                ToolConnectionWait.status.in_(("waiting", "verifying")),
                ToolConnectionWait.tenant_id == context.tenant_id,
                owned_wait_predicate(context.user_id, context.org_id),
            )
            .order_by(ToolConnectionWait.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    ended = [wait for wait in waits if connection_run_id(wait.id) != public_run_id]
    for wait in ended:
        wait.status = "superseded"
    await db.flush()
    return ended


async def record_continuation_run(
    db: AsyncSession, queued: ConversationRunInput, run_id: uuid.UUID
) -> None:
    """The queue claim of ``queued`` started what a released wait continued: an input wait's
    own input, or a retry wait's server retry input (data, ``continuation_run_id``)."""
    await db.execute(
        update(ToolConnectionWait)
        .where(
            ToolConnectionWait.conversation_id == queued.conversation_id,
            ToolConnectionWait.status == "released",
            ToolConnectionWait.continuation_run_id.is_(None),
            or_(
                and_(
                    ToolConnectionWait.target_kind == "input",
                    ToolConnectionWait.input_id == queued.id,
                ),
                and_(
                    ToolConnectionWait.target_kind == "retry",
                    ToolConnectionWait.continuation_input_id == queued.id,
                ),
            ),
        )
        .values(continuation_run_id=run_id)
    )


async def queue_connection_waits(
    db: AsyncSession, input_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, QueueConnectionWait]:
    """The active input wait of each pending queue item that has one."""
    if not input_ids:
        return {}
    rows = await db.execute(
        select(ToolConnectionWait.input_id, ToolConnectionWait.id, ToolConnectionWait.status).where(
            ToolConnectionWait.input_id.in_(input_ids),
            ToolConnectionWait.target_kind == "input",
            ToolConnectionWait.status.in_(ACTIVE),
        )
    )
    return {
        input_id: QueueConnectionWait(wait_id=wait_id, status=status)
        for input_id, wait_id, status in rows.tuples()
        if input_id is not None
    }


__all__ = [
    "HOLDING_KINDS",
    "WAITING_CODE",
    "cancel_input_waits",
    "held_input",
    "is_held",
    "ordered_before",
    "queue_connection_waits",
    "record_continuation_run",
    "require_not_waiting",
    "retry_basis_position",
    "supersede_answered_waits",
    "supersede_retry_waits",
]
