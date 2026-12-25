"""The server submits a command for the user through the browser's path (2-5, D13).

A ``continuing`` connection wait is continued with the same AG-UI command the browser
would send, under the wait's own run ID (``connection_run_id``): a resubmission after a
lost result finds the same receipt. The admission transaction holds the conversation
execution lock (taken in ``find_or_reserve``); just before its commit the wait row is
locked again under its ``continuing`` status and lease token and released in the same
transaction. When the row cannot be locked (a cancel or another job came first) the whole
command rolls back, so a committed command always released its wait and its new input is
never held by it.

The cancel of a checkpoint wait (3-A18) is the in-run card's cancel decision, sent the same
way under the same run ID: whichever of the resume and the cancel commits first holds the
receipt, and the other is refused as a run ID conflict.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Final

from ag_ui.core import RunAgentInput
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.run_decisions import fresh_run_decision_scope
from app.credentials import connection_requirements as requirements
from app.credentials.oauth_refresh import company_keys_after_transaction
from app.dependencies import CurrentUser
from app.models.conversation import Conversation
from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait
from app.services.ag_ui_commands import AgUiRunBinding
from app.services.ag_ui_submission import accept_ag_ui_command
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ContinuingWait:
    """A ``continuing`` wait under the check job's lease."""

    id: uuid.UUID
    token: uuid.UUID


@dataclass(frozen=True, slots=True)
class CancelingWait:
    """An active wait whose user cancels it: the command ends the wait as ``canceled``."""

    id: uuid.UUID


class WaitNotContinuing(Exception):
    """The wait was no longer this job's ``continuing`` claim, or no longer active for a
    cancel; the command rolled back."""


_CONSONANTS: Final = "bcdfghjklmnpqrtv"


def server_run_id(prefix: str, source_id: uuid.UUID) -> str:
    """``prefix`` and the id's 32 hex digits written as consonants, as the browser writes
    its command ids (``newWebCommandId``): a protected conversation's gate inspects the
    run ID as an identifier, and digits of a UUID can read as a postal code, a phone or a
    business number."""
    return prefix + "".join(_CONSONANTS[int(digit, 16)] for digit in source_id.hex)


def connection_run_id(wait_id: uuid.UUID) -> str:
    return server_run_id("moldy-conn-", wait_id)


def retry_command(conversation_id: uuid.UUID, wait_id: uuid.UUID, input_id: uuid.UUID) -> dict:
    """The failed-input retry the browser's "다시 시도" sends (``retryFailedInput``)."""
    return {
        "threadId": str(conversation_id),
        "runId": connection_run_id(wait_id),
        "protocolVersion": "1.0",
        "messages": [],
        "state": {},
        "tools": [],
        "context": [],
        "forwardedProps": {"moldy": {"operation": "retry", "retryInputId": str(input_id)}},
    }


def resume_command(
    conversation_id: uuid.UUID, wait_id: uuid.UUID, entries: Sequence[Mapping[str, object]]
) -> dict:
    """The resume the browser's interrupt answers send (``moldyCommandInput``)."""
    return {
        "threadId": str(conversation_id),
        "runId": connection_run_id(wait_id),
        "protocolVersion": "1.0",
        "messages": [],
        "state": {},
        "tools": [],
        "context": [],
        "forwardedProps": {},
        "resume": [dict(entry) for entry in entries],
    }


async def submit_server_ag_ui_command(
    db: AsyncSession,
    *,
    context: OrgContext,
    user: CurrentUser,
    conversation: Conversation,
    run_input: dict[str, object],
    wait: ContinuingWait | CancelingWait,
    queue_order: tuple[int, int] | None = None,
) -> AgUiRunBinding:
    """Admit ``run_input`` (the wire command) for ``wait``'s user, end the wait in the
    same transaction, then wake the work; a failed wake is left to the queue and delivery
    recovery. Errors are raised after the rollback for the caller to classify;
    ``WaitNotContinuing`` means another path ended the wait.

    A ``ContinuingWait`` is released with what continued it; a ``CancelingWait`` (any
    active status, ``continuing`` too) becomes ``canceled``.

    The admission resolves connections with the card flag's behaviour whatever the flag
    says: an active wait is continued to the end after the flag is turned off (rollout).
    """

    async def release(binding: AgUiRunBinding) -> None:
        query = select(ToolConnectionWait).where(ToolConnectionWait.id == wait.id)
        if isinstance(wait, ContinuingWait):
            query = query.where(
                ToolConnectionWait.status == "continuing",
                ToolConnectionWait.lease_token == wait.token,
            )
        else:
            query = query.where(ToolConnectionWait.status.in_(ACTIVE))
        locked = await db.scalar(query.with_for_update().execution_options(populate_existing=True))
        if locked is None:
            raise WaitNotContinuing(str(wait.id))
        if isinstance(wait, ContinuingWait):
            locked.status = "released"
            locked.continuation = "resumed" if parsed.resume else "retry_submitted"
            locked.continuation_input_id = binding.input_id
            locked.continuation_run_id = binding.run_id
            if locked.target_kind == "retry":
                from app.services.execution_contract.chat import link_retry

                await link_retry(db, locked, context)
        else:
            locked.status = "canceled"
        locked.lease_until = None
        locked.lease_token = None
        await db.flush()

    parsed = RunAgentInput.model_validate(run_input)
    async with company_keys_after_transaction():
        from app.services.execution_contract.chat import continuing_connection

        continuation = (
            continuing_connection(wait.id, wait.token)
            if isinstance(wait, ContinuingWait) and parsed.resume
            else nullcontext()
        )
        with fresh_run_decision_scope(), requirements.card_semantics(), continuation:
            accepted = await accept_ag_ui_command(
                db,
                request=None,
                context=context,
                user=user,
                conversation=conversation,
                run_input=parsed,
                wire_input=run_input,
                queue_order=queue_order,
                audit_metadata={"tool_connection_wait_id": str(wait.id)},
                before_commit=release,
            )
    binding = accepted.binding
    try:
        if binding.input_id is not None:
            await dispatch_next_for_conversation(conversation.id)
        elif binding.run_id is not None:
            from app.services.ag_ui_deferred_delivery import dispatch_ag_ui_run

            await dispatch_ag_ui_run(binding.run_id)
    except Exception as error:
        logger.warning(
            "server AG-UI command awaits worker recovery wait_id=%s: %s",
            wait.id,
            type(error).__name__,
        )
    return binding


__all__ = [
    "CancelingWait",
    "ContinuingWait",
    "WaitNotContinuing",
    "connection_run_id",
    "resume_command",
    "retry_command",
    "server_run_id",
    "submit_server_ag_ui_command",
]
