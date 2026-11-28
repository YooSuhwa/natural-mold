"""Legacy SSE chat routes whose run a run worker executes.

The route accepts the run, stores what the worker needs to start it and issues the job in
that same transaction. Its response then follows the events the worker commits, in the
frames these routes have always sent. A reattachment follows the same stored events.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterable, Mapping, Sequence
from typing import Any

from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import event_names
from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.agent_runtime.streaming import format_sse
from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.org_context import OrgContext
from app.conversation_runs import commands, committed
from app.conversation_runs.jobs import enqueue_stored_run
from app.conversation_runs.site import runs_held_by_workers, runs_on_worker
from app.database import tenant_session
from app.error_codes import conversation_not_found
from app.schemas.conversation_refs import JsonValue
from app.services import (
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_service,
    conversation_stream_service,
)
from app.services.conversation_stream_service import sse_response

# Run metadata of a run these routes hand over: its worker uses the legacy executor.
LEGACY_METADATA = commands.LEGACY_METADATA


def _platform() -> Any:
    return conversation_run_queue_worker._session_factory()  # noqa: SLF001


async def handed() -> bool:
    """Whether a run accepted now is started by a run worker. Call it before any write."""
    return await runs_on_worker(_platform())


async def held_by_worker(db: AsyncSession, run: Any) -> bool:
    """Whether ``run`` was handed over by these routes and has a job a worker holds or
    can take: its stream is then in storage. Runs of other protocols are not followed."""
    return commands.is_legacy(run.metadata_json) and bool(
        await runs_held_by_workers(db, [run.id], _platform())
    )


async def _accepted_run(
    db: AsyncSession, context: OrgContext, conversation_id: uuid.UUID, run_id: uuid.UUID
) -> Any:
    run = await conversation_run_service.get_run_for_user(
        db, conversation_id=conversation_id, run_id=run_id, context=context
    )
    if run is None:
        raise RuntimeError("accepted conversation run was not persisted")
    return run


async def hand_message(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    content: str,
    attachment_ids: Sequence[uuid.UUID] = (),
) -> None:
    """A sent message: stored with the run, its job issued last in the transaction."""
    run = await _accepted_run(db, context, conversation_id, run_id)
    await conversation_run_queue_service.persist_direct_input(
        db,
        context=context,
        run=run,
        client_request_id=f"run:{run_id}",
        input_payload={"messages": [{"role": "user", "content": content}]},
        attachment_ids=list(attachment_ids),
    )
    await enqueue_stored_run(db, context, run_id)


async def hand_fork(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    checkpoint_id: str | None,
    content: str | None = None,
    previous_answer: str | None = None,
) -> None:
    """An edit (``content``) or a regeneration from ``checkpoint_id``."""
    run = await _accepted_run(db, context, conversation_id, run_id)
    messages: list[JsonValue] = [] if content is None else [{"role": "user", "content": content}]
    await commands.store_fork(
        db,
        context,
        run,
        input_payload={"messages": messages},
        checkpoint_id=checkpoint_id,
        previous_answer=previous_answer,
    )
    await enqueue_stored_run(db, context, run_id)


async def hand_respond(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    interrupt_id: str,
    response: Mapping[str, Any],
) -> None:
    """The decisions for the parent run's interrupt, as they were submitted."""
    run = await _accepted_run(db, context, conversation_id, run_id)
    await commands.store_respond(
        db, context, run, params={"interrupt_id": interrupt_id, "response": dict(response)}
    )
    await enqueue_stored_run(db, context, run_id)


def _target(
    conversation_id: uuid.UUID, run_id: uuid.UUID, context: OrgContext
) -> committed.CommittedRun:
    async def authorize(db: AsyncSession) -> None:
        fresh = await resolve_conversation_actor(db, conversation_id, context.user_id)
        if (fresh.org_id, fresh.tenant_id) != (context.org_id, context.tenant_id):
            raise conversation_not_found()

    return committed.CommittedRun(
        conversation_id,
        run_id,
        str(run_id),
        lambda: tenant_session(context, maker=conversation_stream_service.async_session),
        authorize,
    )


async def committed_frames(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    context: OrgContext,
    after_id: str | None,
    *,
    secret_values: Iterable[str] | None = None,
) -> AsyncGenerator[str, None]:
    """The run's stored events as these routes' SSE frames, until its turn has ended."""
    last = after_id
    try:
        async for event in committed.follow(
            _target(conversation_id, run_id, context), after_id=after_id
        ):
            name = event.get("event")
            if not isinstance(name, str) or not name:
                continue
            raw_id = event.get("id")
            event_id = raw_id if isinstance(raw_id, str) and raw_id else None
            yield format_sse(
                name,
                project_and_redact_protocol_data(
                    name, event.get("data") or {}, secret_values=secret_values
                ),
                event_id=event_id,
            )
            last = event_id or last
    except committed.RunLost:
        # The same frame a replay sends for a turn whose executor was lost.
        yield format_sse(
            event_names.STALE,
            {"reason": "broker_lost" if last else "broker_lost_no_id", "last_event_id": last},
        )


def committed_response(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    context: OrgContext,
    *,
    after_id: str | None = None,
    secret_values: Iterable[str] | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> StreamingResponse:
    return sse_response(
        committed_frames(conversation_id, run_id, context, after_id, secret_values=secret_values),
        extra_headers={"X-Run-Id": str(run_id), **(extra_headers or {})},
    )


__all__ = [
    "LEGACY_METADATA",
    "committed_frames",
    "committed_response",
    "hand_fork",
    "hand_message",
    "hand_respond",
    "handed",
    "held_by_worker",
]
