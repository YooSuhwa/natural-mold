"""Trigger execution block 4: terminal success delivery."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.trigger_execution_materialization import TriggerMaterialized
from app.guardrails.conversation_copies import REFUSED_INPUT_PREVIEW
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation_run import ConversationRun
from app.services import trigger_service

logger = logging.getLogger("app.agent_runtime.trigger_executor")


async def deliver_trigger_success(
    db: AsyncSession,
    trigger_id: str,
    materialized: TriggerMaterialized,
    output: Any,
    *,
    refused_run_id: uuid.UUID | None = None,
) -> AgentTriggerRun:
    trigger, run, conversation = materialized.trigger, materialized.run, materialized.conversation
    if refused_run_id is not None:
        # Memory recall and consolidation read the run's preview; a refused request is
        # kept only in the conversation history, as a chat run keeps it (A1, A2).
        refused = await db.get(ConversationRun, refused_run_id)
        if refused is not None:
            refused.input_preview = REFUSED_INPUT_PREVIEW

    await trigger_service.finish_trigger_run(
        db,
        trigger=trigger,
        run=run,
        conversation=conversation,
        status="success",
        output_preview=str(output) if output is not None else None,
        thread_id=str(conversation.id),
        refused=refused_run_id is not None,
    )
    await db.refresh(run)

    logger.info(
        "Trigger %s executed successfully (run #%d)",
        trigger_id,
        trigger.run_count,
    )
    return run


async def deliver_trigger_waiting(
    db: AsyncSession, trigger_id: str, materialized: TriggerMaterialized
) -> AgentTriggerRun:
    """17.3: the run waits for the approval inbox; its resume ends the schedule run."""
    trigger, run, conversation = materialized.trigger, materialized.run, materialized.conversation
    await trigger_service.finish_trigger_run(
        db,
        trigger=trigger,
        run=run,
        conversation=conversation,
        status="waiting",
        output_preview="승인 대기 중",
        thread_id=str(conversation.id),
    )
    run.finished_at = None
    run.duration_ms = None
    await db.commit()
    await db.refresh(run)
    logger.info("Trigger %s waits for an approval decision", trigger_id)
    return run
