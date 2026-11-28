"""``run.start`` post-acceptance/dispatch/response blocks.

The ``run.start`` blocks are verbatim, ordered slices of the original
``conversation_agent_protocol_commands._handle_run_start_command`` body.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse

from app.conversation_runs.jobs import enqueue_stored_run
from app.routers.conversation_agent_protocol_contracts import command_success
from app.routers.conversation_protocol_persistence import QueuedRunStart
from app.routers.conversation_protocol_start import RunStartEntry
from app.services.ag_ui_start_effects import apply_start_effects
from app.services.chat_resource_context_payload import resource_context_user_message

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig
    from app.models.conversation_run import ConversationRun


async def dispatch_queued_run_start(
    entry: RunStartEntry, strategy: str, queued_start: QueuedRunStart
) -> JSONResponse:
    conversation, command, db = entry.conversation, entry.command, entry.db
    queued, enqueue_result, active = queued_start
    if strategy == "interrupt" and enqueue_result.created and active is not None:
        from app.services.conversation_run_worker import get_run_task_registry

        get_run_task_registry().request_cancel(active.id, reason="steer")
    else:
        from app.services.conversation_run_queue_worker import (
            dispatch_next_for_conversation,
        )

        await dispatch_next_for_conversation(conversation.id)
        await db.refresh(queued)
    return command_success(
        command,
        conversation=conversation,
        thread_id=str(conversation.id),
        run_id=str(queued.run_id) if queued.run_id is not None else None,
        input_id=str(queued.id),
        input_status=queued.status,
        revision=queued.revision,
        position=queued.position,
    )


async def finalize_direct_run_start(
    entry: RunStartEntry,
    attachment_ids: list[uuid.UUID],
    preview: str | None,
    cfg: AgentConfig,
    run: ConversationRun,
    *,
    handed: bool = False,
) -> uuid.UUID:
    """Commit the accepted start. ``handed``: a run worker executes it, so its job is
    issued in this same transaction, after the last step that uses the execution proof
    (issuing a job opens a savepoint)."""
    run_id = run.id
    await apply_start_effects(
        entry.db,
        context=entry.context,
        user=entry.user,
        conversation=entry.conversation,
        request=entry.request,
        message_preview=preview,
        attachment_ids=attachment_ids,
        source="langgraph_protocol",
        cfg=cfg,
        run_id=run_id,
    )
    if handed:
        await enqueue_stored_run(entry.db, entry.context, run_id)
    await entry.db.commit()
    return run_id


async def dispatch_direct_run_start(
    entry: RunStartEntry,
    run_id: uuid.UUID,
    cfg: AgentConfig,
    runtime_input_payload: dict[str, Any],
    run_source: str,
    attachment_ids: list[uuid.UUID],
    *,
    handed: bool = False,
) -> JSONResponse:
    conversation, command, user = entry.conversation, entry.command, entry.user
    start_run, executor_fn = entry.start_run, entry.executor_fn
    runtime_input_payload = resource_context_user_message(runtime_input_payload)

    if not handed:  # a handed run has a job: the worker starts it from its stored input
        await start_run(
            run_id=run_id,
            conversation_id=conversation.id,
            cfg=cfg,
            user=user,
            input_payload=runtime_input_payload,
            moldy_source=run_source,
            executor_fn=executor_fn,
            attachment_ids=attachment_ids,
        )
    return command_success(
        command,
        conversation=conversation,
        thread_id=str(conversation.id),
        run_id=str(run_id),
    )
