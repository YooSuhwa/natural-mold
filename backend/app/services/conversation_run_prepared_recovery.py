"""Worker-restart recovery for prepared runs (parent Task 10, I19).

A run carrying the durable materialization pair (``runtime_materialized_at`` +
digest) was committed ``running`` by a process that held its lease. The lease
is process-local. A remote worker can issue a new lease for an opted-in team
wait after verifying its signed history and current execution rights. An
active approval or connection holds that handoff. Any other running orphan
fails with ``prepared_run_lease_missing``, as do its claimed inputs.
A Room assignment with a pending stop records the same lost lease so the
requester can confirm its outcome. Other canceling orphans retain their
existing cancellation acknowledgment.

Candidates are paired, active runs not owned by a live local task (that task
terminalizes its own run). For a row owned by *this* worker instance the
prepared registry is authoritative (``ensure_live_for_marker`` under the
canonical gateway locks; when the gateway is denied — archived organization,
suspended tenant, revoked owner membership — the same decision is made under
the narrow terminal-only locks of ``conversation_run_prepared_denied_recovery``).
A row owned by another worker is treated as
orphaned only when its heartbeat is stale — that is the only cross-process
liveness signal; a remote owner with a fresh heartbeat is left alone. Runs
without the pair stay with the ordinary queue recovery, which may freshly
prepare them. Each row is isolated: one failure never stops the sweep. Independent
children always use a lease, including when ordinary chat runs unleased.
The persisted pair, not the current admission flag, determines recovery after rollback.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_registry import LEASE_MISSING
from app.authz.conversation_run_scope import (
    RunConversationTarget,
    RunExecutionTarget,
    lock_executable_run,
)
from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.org_context import OrgContext
from app.database import tenant_sessions
from app.exceptions import AppError
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_prepared_denied_recovery import (
    locked_orphan_lease_missing,
    record_orphan_outcome,
    terminalize_denied_orphan,
)
from app.services.conversation_run_state import transition_run
from app.services.prepared_run_state import fail_prepared_run

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AsyncSession]


async def _candidates(
    db: AsyncSession,
    *,
    worker_instance_id: str,
    stale_before: datetime,
    run_id: uuid.UUID | None = None,
) -> list[Any]:
    reference_time = func.coalesce(
        ConversationRun.heartbeat_at, ConversationRun.started_at, ConversationRun.created_at
    )
    query = (
        select(
            ConversationRun.id,
            ConversationRun.conversation_id,
            ConversationRun.agent_id,
            ConversationRun.user_id,
            ConversationRun.worker_instance_id,
            Conversation.source.label("conversation_source"),
            Conversation.org_id,
            ConversationRun.execution_contract_version,
            Conversation.tenant_id,
        )
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(
            ConversationRun.runtime_materialized_at.is_not(None),
            ConversationRun.runtime_materialization_sha256.is_not(None),
            ConversationRun.is_active.is_(True),
            ConversationRun.status.in_(("running", "canceling")),
            or_(
                ConversationRun.worker_instance_id == worker_instance_id,
                reference_time <= stale_before,
            ),
        )
    )
    if run_id is not None:
        query = query.where(ConversationRun.id == run_id)
    result = await db.execute(query)
    return list(result.all())


async def _terminalize(
    session_factory: SessionFactory, row: Any, *, worker_instance_id: str, stale_before: datetime
) -> bool:
    sessions = session_factory
    if row.conversation_source == ROOM_SOURCE:
        owner = OrgContext(user_id=row.user_id, org_id=row.org_id, tenant_id=row.tenant_id)
        sessions = tenant_sessions(owner, maker=session_factory)
    async with sessions() as db:
        try:
            if row.conversation_source == ROOM_SOURCE:
                from app.authz.room_execution_scope import room_context_for_run

                context = await room_context_for_run(
                    db, row.id, conversation_id=row.conversation_id
                )
            else:
                context = await resolve_conversation_actor(db, row.conversation_id, row.user_id)
        except AppError:
            context = None
        run = None
        if context is not None and row.agent_id is not None:
            target = RunExecutionTarget(
                row.id, RunConversationTarget(row.conversation_id, row.agent_id, context)
            )
            run = await lock_executable_run(db, target)
        if run is None:
            await db.rollback()
            async with sessions() as denied:
                return await terminalize_denied_orphan(
                    denied, row, worker_instance_id=worker_instance_id, stale_before=stale_before
                )
        if not locked_orphan_lease_missing(
            run,
            observed_owner=row.worker_instance_id,
            worker_instance_id=worker_instance_id,
            stale_before=stale_before,
        ):
            await db.rollback()
            return False
        if run.status == "canceling" and row.conversation_source != ROOM_SOURCE:
            await transition_run(
                db, run, "canceled", cancellation_ack_worker_id=run.worker_instance_id
            )
        else:
            await fail_prepared_run(db, run, LEASE_MISSING)
        await record_orphan_outcome(db, run)
        if row.conversation_source == "ui":
            from app.services.conversation_run_creation_persistence import (
                finalize_run_outputs_for_status,
            )

            if run.status == "failed":
                from app.models.conversation_run_input import ConversationRunInput

                pending = await db.scalar(
                    select(ConversationRunInput.id)
                    .where(
                        ConversationRunInput.conversation_id == run.conversation_id,
                        ConversationRunInput.status == "pending",
                    )
                    .limit(1)
                )
                if pending is not None:
                    parent = await db.get(Conversation, run.conversation_id)
                    if parent is not None:
                        parent.queue_paused = True
                        parent.queue_paused_at = parent.queue_paused_at or run.completed_at
            await finalize_run_outputs_for_status(
                db,
                run,
                "canceled" if run.status == "canceled" else "failed",
                append_terminal_event=run.status == "canceled",
            )
        await db.commit()
        if run.source == "resume" and context is not None:
            from app.approvals.waiters import settle_best_effort

            await settle_best_effort(run.id, run.status, context)
        return True


async def terminalize_orphaned_prepared_runs(
    *, session_factory: SessionFactory, stale_before: datetime, run_id: uuid.UUID | None = None
) -> list[uuid.UUID]:
    """Recover eligible team waits and return only terminalized run IDs."""

    from app.services.conversation_run_worker import get_run_task_registry

    tasks = get_run_task_registry()
    async with session_factory() as db:
        rows = await _candidates(
            db,
            worker_instance_id=tasks.worker_instance_id,
            stale_before=stale_before,
            run_id=run_id,
        )
        held: set[uuid.UUID] = set()
        if run_id is None and rows:
            from app.conversation_runs.site import runs_held_by_workers

            held = await runs_held_by_workers(db, [row.id for row in rows], session_factory)
    failed: list[uuid.UUID] = []
    for row in rows:
        if row.id in tasks.active_run_ids() or row.id in held:
            continue
        try:
            from app.config import settings

            if (
                row.conversation_source == "ui"
                and row.execution_contract_version == 1
                and row.agent_id
                and row.worker_instance_id != tasks.worker_instance_id
                and settings.team_split_enabled
                and settings.team_messaging_enabled
                and settings.prepared_run_lease_enabled
                and settings.chat_run_recovery_enabled
            ):
                from app.agent_runtime.prepared_run_compile import PreparedCompileError
                from app.agent_runtime.prepared_run_input_policy import PreparedRunUnsupportedError
                from app.services.execution_contract.identity import ContractError
                from app.services.team_takeover import takeover

                try:
                    if await takeover(row, session_factory, tasks.worker_instance_id, stale_before):
                        continue
                except (
                    ContractError,
                    PreparedCompileError,
                    PreparedRunUnsupportedError,
                    AppError,
                    KeyError,
                    TypeError,
                    ValueError,
                ) as error:
                    logger.warning(
                        "Team recovery denied run_id=%s reason=%s", row.id, type(error).__name__
                    )
            if await _terminalize(
                session_factory,
                row,
                worker_instance_id=tasks.worker_instance_id,
                stale_before=stale_before,
            ):
                failed.append(row.id)
        except Exception:
            logger.exception("prepared run recovery failed run_id=%s", row.id)
    return failed
