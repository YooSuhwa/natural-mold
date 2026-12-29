"""Conversation run state transitions, cancel intent and heartbeat (Task 10 I4/I9).

Moved unchanged from ``conversation_run_creation``; re-exported by
``conversation_run_service`` (not by ``conversation_run_creation``: that re-export made
importing this module first a circular import).
"""

from __future__ import annotations

import uuid
from datetime import UTC

from sqlalchemy import inspect, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.base import NO_VALUE

from app.authz.conversation_run_scope import origin_conversation_scope
from app.jobs import wake
from app.models.conversation import Conversation
from app.models.conversation_run import RUN_ACTIVE_STATUSES, RUN_TERMINAL_STATUSES, ConversationRun
from app.services.conversation_run_creation import ALLOWED_TRANSITIONS, RunStatus, utc_now_naive
from app.services.conversation_run_envelope_projection import project_owned_envelopes
from app.services.room_assignment_run_state import observe_room_run


async def transition_run(
    db: AsyncSession,
    run: ConversationRun,
    status: RunStatus,
    *,
    worker_instance_id: str | None = None,
    interrupt_id: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    last_event_id: str | None = None,
    api_answer: str | None = None,
    pending_connection: bool = False,
    cancellation_ack_worker_id: str | None = None,
    allow_workerless_cancellation_ack: bool = False,
) -> ConversationRun:
    """run 상태 전이의 단일 진입점.

    동시성 계약: 같은 row 를 갱신하는 경로(worker 전이, heartbeat, cancel API,
    stale sweep)가 서로 다른 세션에서 read-modify-write 하므로, 상태를 바꾸는
    호출자는 run 을 ``with_for_update`` 로 로드해 stale read 기반 lost update 를
    막아야 한다. 단일 프로세스/단일 asyncio 워커(현 기본 배포)에서는 트랜잭션이
    짧아 실질 경합이 드물지만, 멀티 워커 확장 시 이 계약이 필수가 된다.
    """
    if status not in ALLOWED_TRANSITIONS.get(run.status, set()):
        raise ValueError(f"Invalid run status transition: {run.status} -> {status}")

    if status in RUN_TERMINAL_STATUSES and run.cancel_requested_at is not None:
        owner_ack = (
            cancellation_ack_worker_id is not None
            and run.worker_instance_id == cancellation_ack_worker_id
        )
        workerless_ack = allow_workerless_cancellation_ack and run.worker_instance_id is None
        if not (owner_ack or workerless_ack) and (
            cancellation_ack_worker_id is not None or allow_workerless_cancellation_ack
        ):
            raise ValueError("Cancellation acknowledgment requires the owning worker")

    if "execution_contract_version" in inspect(run).unloaded:
        await db.refresh(run, attribute_names=["execution_contract_version"])
    pinned = run.execution_contract_version is not None
    if pinned:
        missing = {"org_id", "tenant_id", "owner_generation", "interrupt_id"} & inspect(
            run
        ).unloaded
        if missing:
            await db.refresh(run, attribute_names=list(missing))
        from app.authz.execution_mode import bind_org, require_enabled

        if not run.org_id or not run.tenant_id:
            raise ValueError("missing execution scope")
        await bind_org(db, run.tenant_id, run.org_id)
        if status == "running":
            require_enabled(run.tenant_id, run.org_id)
    now = utc_now_naive()
    previous_status = run.status
    run.status = status
    if last_event_id:
        run.last_event_id = last_event_id

    if status == "running":
        run.is_active = True
        run.started_at = run.started_at or now
        run.heartbeat_at = now
        if worker_instance_id:
            run.worker_instance_id = worker_instance_id
    elif status == "canceling":
        run.is_active = True
        run.cancel_requested_at = run.cancel_requested_at or now
    elif status in RUN_TERMINAL_STATUSES:
        run.is_active = False
        run.completed_at = run.completed_at or now
        if run.cancel_requested_at is not None:
            owner_ack = (
                cancellation_ack_worker_id is not None
                and run.worker_instance_id == cancellation_ack_worker_id
            )
            workerless_ack = allow_workerless_cancellation_ack and run.worker_instance_id is None
            if owner_ack or workerless_ack:
                run.cancellation_acknowledged_at = run.cancellation_acknowledged_at or now
        if status == "interrupted" and interrupt_id:
            run.interrupt_id = interrupt_id
        if status in {"failed", "stale"}:
            run.error_code = error_code
            run.error_message = error_message

    if status in {"canceling", "canceled", "completed", "failed", "stale"}:
        from app.child_tasks.persistence import settle_parent_children

        await settle_parent_children(db, run)

    if status in RUN_TERMINAL_STATUSES:
        from app.services.ag_ui_delivery_scope import clear_private_delivery

        if pinned:
            from app.services.execution_contract.admission import transition
            from app.services.execution_contract.effects import mark_uncertain

            await mark_uncertain(db, run.id, run.owner_generation)
            if not (status == "failed" and pending_connection):
                await transition(db, run)
        await clear_private_delivery(db, run)
    await project_owned_envelopes(db, run, api_answer=api_answer)
    await db.flush()
    if (
        status == "completed"
        and run.run_source == "CHAT"
        and run.source in {"chat", "start", "resume"}
        and run.org_id
        and run.tenant_id
    ):
        await db.execute(
            update(Conversation)
            .where(
                origin_conversation_scope(run),
                Conversation.source == "ui",
                Conversation.last_activity_source == "user",
                Conversation.agent_lifecycle_state != "purged",
            )
            .values(
                unread_count=Conversation.unread_count + 1,
                last_unread_at=run.completed_at,
                last_activity_at=(run.completed_at or now).replace(tzinfo=UTC),
            )
        )
    await observe_room_run(db, run, previous_status=previous_status)
    await wake.announce(db, run.id)
    conversation_id = inspect(run).attrs.conversation_id.loaded_value
    if conversation_id is not NO_VALUE:
        await wake.announce(db, conversation_id)
    return run


async def request_cancel_run(
    db: AsyncSession,
    run: ConversationRun,
    *,
    reason: str = "stop",
) -> ConversationRun:
    if run.status in RUN_TERMINAL_STATUSES or run.status == "canceling":
        return run
    if run.status not in {"queued", "running"}:
        raise ValueError(f"Run cannot be canceled from status: {run.status}")
    run.cancel_reason = reason
    return await transition_run(db, run, "canceling")


async def heartbeat_run(
    db: AsyncSession, run_id: uuid.UUID, *, worker_instance_id: str | None = None
) -> bool:
    """Renew the run's heartbeat. With ``worker_instance_id``: only for that owner."""
    statement = update(ConversationRun).where(
        ConversationRun.id == run_id,
        ConversationRun.is_active.is_(True),
        ConversationRun.status.in_(RUN_ACTIVE_STATUSES),
    )
    if worker_instance_id is not None:
        statement = statement.where(ConversationRun.worker_instance_id == worker_instance_id)
    renewed = await db.scalar(
        statement.values(heartbeat_at=utc_now_naive()).returning(ConversationRun.id)
    )
    return renewed is not None
