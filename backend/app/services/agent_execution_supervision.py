"""Pre-start cancel ack and cancel/heartbeat polling for owned executions.

Split from ``agent_execution_runtime`` (at its size cap); the facade re-exports
both names. Collaborators that tests patch on the facade (``async_session``,
``get_run_task_registry``) are read from it at call time.

``poll_cancel`` (I24 H2/M4): a ``canceling`` row owned by this worker, or a row
that became terminal/inactive elsewhere (archive cascade, another worker's
stale sweep) cancels the local task, unless the owner itself is already
writing its terminal (``OwnerFlags.finishing``). With ``heartbeat=True`` the poll
also renews ``heartbeat_at`` on the chat heartbeat cadence, for the run this process
still owns, so another process's stale sweep never fails a live run: the sweep runs on
the scheduler leader and only knows the leader's own tasks.

A poll that cannot reach the database is retried on a fresh session. Nothing was
decided by the failed read, and the body it supervises is not the one to fail for it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import load_only, noload

from app.database import tenant_session
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun
from app.services import conversation_run_service
from app.services.cancel_deferred import finish_then_cancel

logger = logging.getLogger(__name__)
_RECONNECT_SECONDS = 1.0


@dataclass(slots=True)
class OwnerFlags:
    """Mutable owner state shared by the owner body and its poll task."""

    finishing: bool = False
    api_answer: str | None = None


def _owned() -> Any:
    from app.services import agent_execution_runtime

    return agent_execution_runtime


async def ack_prestart_cancel(request: Any) -> None:
    async with tenant_session(request.context, maker=_owned().async_session) as db:
        run = await db.scalar(
            select(ConversationRun)
            .join(Conversation, Conversation.id == ConversationRun.conversation_id)
            .join(Agent, Agent.id == ConversationRun.agent_id)
            .options(
                load_only(
                    ConversationRun.id,
                    ConversationRun.conversation_id,
                    ConversationRun.agent_id,
                    ConversationRun.user_id,
                    ConversationRun.status,
                    ConversationRun.is_active,
                    ConversationRun.worker_instance_id,
                    ConversationRun.cancel_requested_at,
                    ConversationRun.cancellation_acknowledged_at,
                    ConversationRun.completed_at,
                    raiseload=True,
                ),
                noload(ConversationRun.metrics),
            )
            .where(
                ConversationRun.id == request.run_id,
                ConversationRun.conversation_id == request.conversation_id,
                ConversationRun.agent_id == request.root_agent_id,
                ConversationRun.user_id == request.context.user_id,
                ConversationRun.status == "canceling",
                ConversationRun.worker_instance_id.is_(None),
                Conversation.id == request.conversation_id,
                Conversation.agent_id == request.root_agent_id,
                Conversation.user_id == request.context.user_id,
                Conversation.org_id == request.context.org_id,
                Conversation.tenant_id == request.context.tenant_id,
                Agent.id == request.root_agent_id,
                Agent.user_id == request.context.user_id,
                Agent.org_id == request.context.org_id,
                Agent.tenant_id == request.context.tenant_id,
            )
            .with_for_update(of=ConversationRun)
            .execution_options(populate_existing=True, autoflush=False)
        )
        if run is None:
            return
        await conversation_run_service.transition_run(
            db,
            run,
            "canceled",
            allow_workerless_cancellation_ack=True,
        )
        await db.commit()


async def _heartbeat(runtime: Any) -> None:
    request = runtime.request
    async with tenant_session(request.context, maker=_owned().async_session) as db:
        await conversation_run_service.heartbeat_run(
            db, request.run_id, worker_instance_id=runtime.worker_instance_id
        )
        await db.commit()


def _interval() -> float:
    from app.services.conversation_run_worker import _heartbeat_interval_seconds

    return _heartbeat_interval_seconds()


async def poll_cancel(runtime: Any, heartbeat: bool = False) -> None:
    owned = _owned()
    registry = owned.get_run_task_registry()
    run_id = runtime.request.run_id
    next_beat = time.monotonic() + _interval()

    async def read_run() -> Any:
        async with tenant_session(runtime.request.context, maker=owned.async_session) as db:
            row = await db.execute(
                select(ConversationRun)
                .options(
                    load_only(
                        ConversationRun.id,
                        ConversationRun.status,
                        ConversationRun.is_active,
                        ConversationRun.worker_instance_id,
                        raiseload=True,
                    ),
                    noload(ConversationRun.metrics),
                )
                .where(ConversationRun.id == run_id)
            )
            return row.scalar_one_or_none()

    async def poll() -> bool:
        """One read (and a due beat); ``True`` ends the poll."""
        nonlocal next_beat
        run = await read_run()
        if run is None:
            return True
        if run.status in RUN_TERMINAL_STATUSES or not run.is_active:
            if not runtime.flags.finishing:
                registry.request_cancel(run_id, reason="stop")
            return True
        if run.status == "canceling" and run.worker_instance_id == runtime.worker_instance_id:
            registry.request_cancel(run.id, reason="stop")
            return True
        if heartbeat and time.monotonic() >= next_beat:
            await _heartbeat(runtime)
            next_beat = time.monotonic() + _interval()
        return False

    delay = owned._CANCEL_POLL_SECONDS  # noqa: SLF001
    while True:
        await anyio.sleep(delay)
        # The owner cancels this poller when the body ends; never mid-statement.
        try:
            if await finish_then_cancel(poll()):
                return
        except (OSError, DBAPIError) as error:
            if isinstance(error, DBAPIError) and not error.connection_invalidated:
                raise
            # Ownership and cancellation are rechecked on a fresh session.
            if delay < _RECONNECT_SECONDS:
                logger.warning(
                    "owned run poll connection lost run_id=%s error=%s",
                    run_id,
                    type(error).__name__,
                )
            delay = _RECONNECT_SECONDS
        else:
            delay = owned._CANCEL_POLL_SECONDS  # noqa: SLF001


__all__ = ["OwnerFlags", "ack_prestart_cancel", "poll_cancel"]
