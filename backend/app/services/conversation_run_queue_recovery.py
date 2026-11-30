from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select

from app.config import settings
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.services.conversation_run_cancellation_recovery import (
    finalize_workerless_cancel_before_start,
)
from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
from app.services.conversation_run_queue_launch import facade_attr
from app.services.conversation_run_steer_rollover import recover_terminal_steers

logger = logging.getLogger("app.services.conversation_run_queue_worker")


async def recover_conversation_queue() -> int:
    """Recover claim-before-launch gaps and dispatch idle persisted queues."""
    registry = facade_attr("get_run_task_registry")()
    # Task 10 I19: a paired run without a live lease fails; it is never relaunched.
    try:
        await terminalize_orphaned_prepared_runs(
            session_factory=facade_attr("_session_factory")(),
            stale_before=utc_now_naive() - timedelta(seconds=settings.chat_run_stale_after_seconds),
        )
    except Exception:  # noqa: BLE001 - never block queue recovery
        logger.exception("prepared run recovery sweep failed")
    await finalize_workerless_cancel_before_start(
        session_factory=facade_attr("_session_factory")(),
        protected_run_ids=tuple(registry.active_run_ids()),
    )
    from app.services.conversation_goal_worker import recover_goal_attempts

    await recover_terminal_steers(
        facade_attr("_session_factory")(), facade_attr("_company_session")
    )
    await recover_goal_attempts()
    from app.async_tasks.results import recover_task_results

    try:
        await recover_task_results()
    except Exception:  # noqa: BLE001 - never block queue recovery
        logger.exception("background task result recovery failed")
    from app.async_tasks.slots import recover_waiting

    try:
        await recover_waiting()
    except Exception:  # noqa: BLE001 - never block queue recovery
        logger.exception("background task turn recovery failed")
    from app.conversation_messages.service import recover_replies

    try:
        await recover_replies()
    except Exception:  # noqa: BLE001 - never block queue recovery
        logger.exception("conversation reply recovery failed")
    from app.async_tasks.slots import waits_for_turn

    async with facade_attr("_session_factory")()() as db:
        claimed_result = await db.execute(
            select(ConversationRunInput.id, ConversationRunInput.run_id)
            .join(ConversationRun, ConversationRun.id == ConversationRunInput.run_id)
            .where(
                ConversationRunInput.status == "claimed",
                ConversationRun.status == "queued",
                ConversationRun.worker_instance_id.is_(None),
                # A task's run that waits for its turn is started by its turn, not here.
                ~waits_for_turn(db),
            )
        )
        claimed_ids = [
            item.id for item in claimed_result.all() if item.run_id not in registry.active_run_ids()
        ]
        pending_result = await db.execute(
            select(ConversationRunInput.conversation_id)
            .join(Conversation, Conversation.id == ConversationRunInput.conversation_id)
            .where(
                ConversationRunInput.status == "pending",
                Conversation.queue_paused.is_(False),
            )
            .distinct()
        )
        pending_conversation_ids = list(pending_result.scalars().all())

    from app.services.ag_ui_deferred_delivery import recover_ag_ui_deliveries

    launched = await recover_ag_ui_deliveries(registry=registry)
    for input_id in claimed_ids:
        if await facade_attr("launch_claimed_input")(input_id) is not None:
            launched += 1
    for conversation_id in pending_conversation_ids:
        try:
            if await facade_attr("dispatch_next_for_conversation")(conversation_id) is not None:
                launched += 1
        except AppError:
            logger.info(
                "queue recovery skipped non-executable conversation conversation_id=%s",
                conversation_id,
            )
    return launched
