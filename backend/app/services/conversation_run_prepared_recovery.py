"""Worker-restart recovery for prepared runs (parent Task 10, I19).

A run carrying the durable materialization pair (``runtime_materialized_at`` +
digest) was committed ``running`` by a process that held its lease. The lease
is process-local and never reconstructible, so once no owner can still hold it
the run terminalizes without rebuilding its configuration. A running orphan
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
from app.config import settings
from app.database import tenant_sessions
from app.exceptions import AppError
from app.models.conversation import INDEPENDENT_JOB_SOURCE, ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_prepared_denied_recovery import (
    locked_orphan_lease_missing,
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
    elif not settings.prepared_run_lease_enabled:
        # A rollback of new materializations does not erase a Room's previously
        # committed lease. A lost one still has to release its assignment slot.
        query = query.where(Conversation.source.in_((INDEPENDENT_JOB_SOURCE, ROOM_SOURCE)))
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
        if context is not None:
            target = RunExecutionTarget(
                row.id, RunConversationTarget(row.conversation_id, row.agent_id, context)
            )
            run = await lock_executable_run(db, target)
        if run is None:
            # Gateway denied (archived org, suspended tenant, revoked membership):
            # worker loss must still terminalize, via the narrow terminal-only path.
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
        await db.commit()
        return True


async def terminalize_orphaned_prepared_runs(
    *, session_factory: SessionFactory, stale_before: datetime, run_id: uuid.UUID | None = None
) -> list[uuid.UUID]:
    """Terminalize every orphaned paired run; return the terminalized run IDs."""

    # conversation_run_worker imports the sweep module — keep the import call-local.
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
        if row.agent_id is None or row.id in tasks.active_run_ids() or row.id in held:
            continue
        try:
            if await _terminalize(
                session_factory,
                row,
                worker_instance_id=tasks.worker_instance_id,
                stale_before=stale_before,
            ):
                failed.append(row.id)
        except Exception:  # noqa: BLE001 - isolate rows; the next sweep retries
            logger.exception("prepared run recovery failed run_id=%s", row.id)
    return failed
