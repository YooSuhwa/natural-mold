"""Create the wait that holds a chat request until its tool connection is in place.

The start stage (2-2) waits the new pending input; the worker stage (2-3) waits the failed
input the server retries. A new wait is ``verifying`` and due now (2-A30): a connection
finished in another tab while the request was being saved found no row to wake, so the
first check resolves it.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import QueryParams

from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.credentials import connection_requirements as requirements
from app.models.conversation import INDEPENDENT_JOB_SOURCE, ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import ToolConnectionWait
from app.services.ag_ui_retry import retry_eligible
from app.services.ag_ui_start_input import RETRY_REQUEST_PREFIX
from app.services.tool_connection_wait_store import set_requirements

CONNECTION_WAIT_HEADER: Final = "X-Moldy-Connection-Wait"
"""The browser's ``1`` says it shows a wait card for a start that waits (2-2, 2-A8c). The
browser now sends ``CONNECTION_WAIT_QUERY``; a tab opened before that still sends this
header, so the server and its CORS list keep accepting it."""

CONNECTION_WAIT_QUERY: Final = "connectionWait"
"""The same ``1`` as a query parameter of the start. A cross-origin start that carries it
asks the server's CORS list for no new header, which a server from before the wait
refuses; that server ignores the parameter and answers as stage 1 does."""


def connection_wait_requested(request: Request) -> bool:
    """The browser shows a wait card for this start, by the header or the parameter. A
    request built in the process without a query string has no parameter."""
    query = QueryParams(request.scope.get("query_string", b""))
    return (
        request.headers.get(CONNECTION_WAIT_HEADER) == "1"
        or query.get(CONNECTION_WAIT_QUERY) == "1"
    )


def _new_wait(
    *,
    context: OrgContext,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    target_kind: Literal["input", "retry"],
    input_id: uuid.UUID,
    source_run_id: uuid.UUID | None = None,
) -> ToolConnectionWait:
    return ToolConnectionWait(
        id=uuid.uuid4(),
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        user_id=context.user_id,
        conversation_id=conversation_id,
        agent_id=agent_id,
        target_kind=target_kind,
        input_id=input_id,
        source_run_id=source_run_id,
        status="verifying",
        available_at=utc_now_naive(),
    )


async def _add(
    db: AsyncSession, wait: ToolConnectionWait, items: Sequence[Mapping[str, Any]]
) -> ToolConnectionWait:
    db.add(wait)
    await set_requirements(db, wait, items)
    await db.flush()
    return wait


async def open_input_wait(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    input_id: uuid.UUID,
    items: Sequence[Mapping[str, Any]],
) -> ToolConnectionWait:
    """2-2: wait the start's pending input, in the transaction that saves it."""
    wait = _new_wait(
        context=context,
        conversation_id=conversation_id,
        agent_id=agent_id,
        target_kind="input",
        input_id=input_id,
    )
    return await _add(db, wait, items)


async def _user_retry(db: AsyncSession, conversation_id: uuid.UUID, input_id: uuid.UUID) -> bool:
    """A retry the user pressed. The server's retry has the same request id, so the input a
    wait continued with is the server's (2-A29)."""
    request_id = await db.scalar(
        select(ConversationRunInput.client_request_id).where(ConversationRunInput.id == input_id)
    )
    if request_id is None or not request_id.startswith(RETRY_REQUEST_PREFIX):
        return False
    continued = await db.scalar(
        select(ToolConnectionWait.id)
        .where(
            ToolConnectionWait.conversation_id == conversation_id,
            ToolConnectionWait.continuation_input_id == input_id,
        )
        .limit(1)
    )
    return continued is None


async def _rolled_back(db: AsyncSession, input_id: uuid.UUID) -> bool:
    """The rollback command ended a wait of this input: it runs into the stage 1 card, also
    while a process still has the wait flag on (2-A23)."""
    found = await db.scalar(
        select(ToolConnectionWait.id)
        .where(
            ToolConnectionWait.input_id == input_id,
            ToolConnectionWait.continuation == "rolled_back",
        )
        .limit(1)
    )
    return found is not None


@dataclass(frozen=True, slots=True)
class _RetryTarget:
    """What the check job's target check reads of the retry wait about to open."""

    conversation_id: uuid.UUID
    input_id: uuid.UUID
    source_run_id: uuid.UUID
    target_kind: str = "retry"


async def open_retry_wait(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_source: str,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID | None,
    input_id: uuid.UUID,
    run_id: uuid.UUID,
    items: Sequence[Mapping[str, Any]],
) -> uuid.UUID | None:
    """2-3: in the transaction that failed the claimed input and its run for ``items``, wait
    for the server to retry the input once connected. Only with the wait flag, when every
    reason is one connecting fixes, the input could be retried as a new chat turn
    (``retry_eligible``: no goal followup, steer, agent input, resume or run command), the
    conversation is not protected (the check job's target check, which locks nothing), the
    input is not a retry the user pressed and the rollback command did not end a wait of
    it. Returns the new wait's id, else ``None`` (the failed run's card alone, 1-5)."""
    if (
        agent_id is None
        or not requirements.wait_enabled()
        or not requirements.waitable(items)
        or conversation_source in (ROOM_SOURCE, INDEPENDENT_JOB_SOURCE)
        or isinstance(context, RoomExecutionContext)
        or await _user_retry(db, conversation_id, input_id)
        or await _rolled_back(db, input_id)
        or not await retry_eligible(
            db,
            context=context,
            conversation_id=conversation_id,
            agent_id=agent_id,
            input_id=input_id,
        )
    ):
        return None
    from app.services.tool_connection_wait_worker import target_open

    if not await target_open(db, context, _RetryTarget(conversation_id, input_id, run_id)):
        return None
    wait = _new_wait(
        context=context,
        conversation_id=conversation_id,
        agent_id=agent_id,
        target_kind="retry",
        input_id=input_id,
        source_run_id=run_id,
    )
    return (await _add(db, wait, items)).id


async def open_run_retry_wait(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation: Conversation,
    run: ConversationRun,
    items: Sequence[Mapping[str, Any]],
) -> uuid.UUID | None:
    """2-3 where the run executor fails a launched run for ``items`` (1-5): the run's
    claimed input waits as a failed launch's does (``open_retry_wait``), in the failing
    transition, which holds ``conversation`` locked before the run."""
    claimed = (
        await db.execute(
            select(ConversationRunInput.id, ConversationRunInput.agent_id).where(
                ConversationRunInput.run_id == run.id,
                ConversationRunInput.conversation_id == conversation.id,
                ConversationRunInput.status == "claimed",
            )
        )
    ).one_or_none()
    if claimed is None:
        return None
    return await open_retry_wait(
        db,
        context=context,
        conversation_source=conversation.source,
        conversation_id=conversation.id,
        agent_id=claimed.agent_id,
        input_id=claimed.id,
        run_id=run.id,
        items=items,
    )


__all__ = [
    "CONNECTION_WAIT_HEADER",
    "CONNECTION_WAIT_QUERY",
    "connection_wait_requested",
    "open_input_wait",
    "open_retry_wait",
    "open_run_retry_wait",
]
