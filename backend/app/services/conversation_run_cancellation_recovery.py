from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, noload

from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.authz.conversation_maintenance import (
    ConversationMaintenanceTarget,
    lock_maintenance_conversation,
)
from app.authz.platform_scope import PlatformScope
from app.models.conversation import ROOM_SOURCE
from app.models.conversation_run import ConversationRun, run_attribution_attrs
from app.models.conversation_run_input import ConversationRunInput
from app.services import conversation_run_service
from app.services.conversation_audit_service import record_conversation_run_audit
from app.services.conversation_run_metrics_service import persist_run_metrics


async def finalize_workerless_cancel_before_start(
    *,
    session_factory: Callable[[], AsyncSession],
    protected_run_ids: Sequence[uuid.UUID],
) -> list[uuid.UUID]:
    """ACK cancellation only after locking and proving no worker owns the run."""
    async with session_factory() as db:
        conditions = [
            ConversationRun.status == "canceling",
            ConversationRun.is_active.is_(True),
            ConversationRun.worker_instance_id.is_(None),
        ]
        if protected_run_ids:
            conditions.append(ConversationRun.id.notin_(list(protected_run_ids)))
        candidates = list(
            (
                await db.execute(
                    select(
                        ConversationRun.id,
                        ConversationRun.conversation_id,
                        ConversationRun.user_id,
                    ).where(*conditions)
                )
            ).all()
        )

    finalized_conversations: list[uuid.UUID] = []
    for run_id, conversation_id, user_id in candidates:
        async with session_factory() as db:
            conversation = await lock_maintenance_conversation(
                db, ConversationMaintenanceTarget(conversation_id, user_id, PlatformScope())
            )
            if conversation is None:
                continue
            run = await db.scalar(
                select(ConversationRun)
                .options(
                    load_only(
                        ConversationRun.id,
                        ConversationRun.conversation_id,
                        ConversationRun.user_id,
                        ConversationRun.agent_id,
                        ConversationRun.source,
                        ConversationRun.status,
                        ConversationRun.is_active,
                        ConversationRun.worker_instance_id,
                        ConversationRun.completed_at,
                        ConversationRun.cancel_requested_at,
                        ConversationRun.cancellation_acknowledged_at,
                        *run_attribution_attrs(),
                        raiseload=True,
                    ),
                    noload(ConversationRun.metrics),
                )
                .where(ConversationRun.id == run_id)
                .with_for_update()
                .execution_options(populate_existing=True, autoflush=False)
            )
            if (
                run is None
                or run.conversation_id != conversation.id
                or run.user_id != conversation.user_id
                or run.status != "canceling"
                or not run.is_active
                or run.worker_instance_id is not None
            ):
                continue
            bound_input = await db.scalar(
                select(ConversationRunInput)
                .options(
                    load_only(
                        ConversationRunInput.id,
                        ConversationRunInput.conversation_id,
                        ConversationRunInput.user_id,
                        ConversationRunInput.run_id,
                        ConversationRunInput.status,
                        ConversationRunInput.revision,
                        raiseload=True,
                    )
                )
                .where(ConversationRunInput.run_id == run.id)
                .with_for_update()
                .execution_options(populate_existing=True, autoflush=False)
            )
            if bound_input is not None and (
                bound_input.conversation_id != conversation.id
                or bound_input.user_id != conversation.user_id
            ):
                bound_input = None
            await conversation_run_service.transition_run(
                db,
                run,
                "canceled",
                allow_workerless_cancellation_ack=True,
            )
            if bound_input is not None and conversation.source != ROOM_SOURCE:
                # Room inputs retain their claim. Its physical run carries the canceled
                # status, just as it does when cancellation arrives after execution starts.
                bound_input.status = "canceled"
                bound_input.run_id = None
                bound_input.revision += 1
            await conversation_run_service.finalize_run_outputs_for_status(
                db,
                run,
                "canceled",
                append_terminal_event=True,
            )
            # The owning worker's cancel-before-start path stores an empty snapshot;
            # store the same one so a run reads alike whichever path finished it.
            await persist_run_metrics(
                db,
                run_id=run.id,
                snapshot=RunMetricsAccumulator(started_at=None).finalize("canceled"),
            )
            await record_conversation_run_audit(
                db,
                action="conversation.run_canceled",
                run=run,
                status="canceled",
            )
            await db.commit()
            finalized_conversations.append(conversation_id)
    return finalized_conversations


__all__ = ["finalize_workerless_cancel_before_start"]
