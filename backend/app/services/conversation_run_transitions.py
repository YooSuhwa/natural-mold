"""Run execution target, state transitions, and heartbeat (Task 10 I4 worker split)."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.run_metrics_types import TerminalRunState
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.conversation_run_scope import (
    RunConversationTarget,
    RunExecutionTarget,
    lock_executable_run,
    owned_run_predicate,
)
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.worker_conversation_scope import WorkerConversationTarget, load_worker_conversation
from app.chat_recovery.identity import ATTACHMENT_LOADER, pin_recovery_digest
from app.chat_recovery.model_attempts import new_model_attempt_budget
from app.config import settings
from app.conversation_runs.room_controls import supports_room_controls
from app.credentials import connection_requirements as requirements
from app.database import TenantScoped
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.observability.conversation_privacy import private_chat_diagnostics
from app.observability.langfuse import record_wait, waiting_since
from app.services import conversation_run_service, trace_storage
from app.services.conversation_run_fence import (
    RunFence,
    RunOwnershipLost,
    claim_run_owner,
    current_run_fence,
    lock_run_fence,
)
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.services.conversation_run_task_registry import (
    _CANCEL_POLL_SECONDS,
    CancelReason,
    RunTaskRegistry,
    _session_factory,
    _tenant_session,
    worker_attr,
)
from app.services.independent_job_notifications import lock_job_for_terminal, project_job_terminal
from app.services.partial_model_output import (
    PARTIAL_OUTPUT_KEY,
    PARTIAL_STREAM_ERROR,
    PartialOutput,
)
from app.services.run_feature_settings import configure_run_steering
from app.services.run_state_observer import observe_run_state

logger = logging.getLogger("app.services.conversation_run_worker")


def _effective_terminal_status(
    run: ConversationRun,
    proposed_status: TerminalRunState,
    *,
    cancellation_ack_worker_id: str | None,
    allow_workerless_cancellation_ack: bool,
) -> TerminalRunState:
    owner_ack = (
        cancellation_ack_worker_id is not None
        and run.worker_instance_id == cancellation_ack_worker_id
    )
    workerless_ack = allow_workerless_cancellation_ack and run.worker_instance_id is None
    if proposed_status != "stale" and run.status == "canceling" and (owner_ack or workerless_ack):
        return "canceled"
    return proposed_status


async def _transition(
    run_id: uuid.UUID,
    status: TerminalRunState,
    *,
    worker_instance_id: str | None = None,
    interrupt_id: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    connection: Sequence[Mapping[str, Any]] = (),
    connection_refused: Sequence[Mapping[str, Any]] = (),
    cancellation_ack_worker_id: str | None = None,
    allow_workerless_cancellation_ack: bool = False,
    require_unstarted: bool = False,
    require_owned_cancel: bool = False,
    run_metrics: RunMetricsAccumulator,
    model_name: str,
    terminal_event_for_status: Callable[[TerminalRunState], dict[str, Any]] | None = None,
    tenant: TenantScoped,
    llm_credential_scope: str | None = None,
    partial_output: PartialOutput | None = None,
    fork_target: WorkerConversationTarget | None = None,
    retry_target: WorkerConversationTarget | None = None,
    persist_resume_outputs: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> tuple[ConversationRun | None, TerminalRunState]:
    """Commit the run's terminal state.

    A failure kept with its ``connection`` for the card (1-5) also opens, in the same
    transaction, the ``retry`` wait of ``retry_target``'s conversation, locked before the
    run (2-3); the owners of its requirements hear after the commit (2-6).
    ``connection_refused``: the run's subagents' connection refusals, added to the left-out
    tools the run kept when it started (5); an ``interrupted`` run holds them apart, and the
    snapshot places them (``ag_ui_snapshot._attach_connection_skipped``).
    """
    wait_id: uuid.UUID | None = None
    async with _tenant_session(tenant) as session:
        fork_conversation = (
            await load_worker_conversation(session, fork_target)
            if fork_target is not None and status in {"completed", "interrupted"}
            else None
        )
        retry_conversation = (
            await load_worker_conversation(session, retry_target)
            if retry_target is not None
            and status == "failed"
            and connection
            and requirements.wait_enabled()
            else None
        )
        job = (
            await lock_job_for_terminal(session, run_id)
            if status in {"completed", "interrupted"}
            else None
        )
        fence = current_run_fence()
        if fence is not None:
            if run_id != fence.run_id:
                raise RunOwnershipLost("Mismatched terminal run")
            await trace_storage.lock_event_parent(session, fence.conversation_id)
            run = await lock_run_fence(session, fence, allow_canceling=True)
        else:
            run = await session.get(ConversationRun, run_id, with_for_update=True)
            if run is not None and run.owner_generation > 0:
                raise RunOwnershipLost("Missing terminal ownership")
        if require_owned_cancel and (
            fence is None
            or run is None
            or status != "canceled"
            or run.status != "canceling"
            or run.cancel_reason not in {"stop", "steer"}
            or run.worker_instance_id != cancellation_ack_worker_id
        ):
            raise RunOwnershipLost("No pending cancellation for this worker")
        if require_unstarted and (run is None or run.status != "queued" or run.worker_instance_id):
            raise RunOwnershipLost("Run already claimed")
        if run is None:
            return None, status
        effective_status = _effective_terminal_status(
            run,
            status,
            cancellation_ack_worker_id=cancellation_ack_worker_id,
            allow_workerless_cancellation_ack=allow_workerless_cancellation_ack,
        )
        try:
            if effective_status == "completed" and job is not None:
                from app.team.parking import hidden_interrupt, unfinished

                private_wait = await hidden_interrupt(session, run)
                if private_wait:
                    effective_status = "interrupted"
                    interrupt_id = private_wait
                elif await unfinished(session, run):
                    effective_status = "failed"
                    error_code = "team_reply_closed"
                    error_message = "필수 질문에 대한 답변을 반영하지 못했습니다."
            metrics_snapshot = run_metrics.finalize(effective_status)
            terminal_event = (
                terminal_event_for_status(effective_status)
                if terminal_event_for_status is not None
                else None
            )
            if terminal_event is not None or effective_status == "canceled":
                await conversation_run_service.finalize_run_outputs_for_status(
                    session,
                    run,
                    effective_status,
                    append_terminal_event=terminal_event is None,
                    terminal_event=terminal_event,
                )
            if (
                fork_conversation is not None
                and fork_target is not None
                and effective_status in {"completed", "interrupted"}
            ):
                from app.services.ag_ui_fork_branch import adopt_fork_branch

                await adopt_fork_branch(session, fork_conversation, fork_target.context, run)
            await conversation_run_service.transition_run(
                session,
                run,
                effective_status,
                pending_connection=bool(
                    connection and retry_conversation is not None and retry_target is not None
                ),
                worker_instance_id=worker_instance_id,
                interrupt_id=interrupt_id,
                error_code=error_code,
                error_message=error_message,
                cancellation_ack_worker_id=cancellation_ack_worker_id,
                allow_workerless_cancellation_ack=allow_workerless_cancellation_ack,
            )
            requirements.record_refused(
                run, connection_refused, interrupted=effective_status == "interrupted"
            )
            if effective_status == "failed" and connection:
                run.metadata_json = {
                    **(run.metadata_json or {}),
                    requirements.CONNECTION_KEY: [dict(item) for item in connection],
                }
                if retry_conversation is not None and retry_target is not None:
                    from app.services.tool_connection_wait_open import open_run_retry_wait

                    wait_id = await open_run_retry_wait(
                        session,
                        context=retry_target.context,
                        conversation=retry_conversation,
                        run=run,
                        items=connection,
                    )
                    if not wait_id and run.execution_contract_version:
                        from app.services.execution_contract.admission import transition

                        await transition(session, run)
            if (
                effective_status == "failed"
                and error_code == PARTIAL_STREAM_ERROR
                and partial_output
            ):
                run.metadata_json = {
                    **(run.metadata_json or {}),
                    PARTIAL_OUTPUT_KEY: partial_output.model_dump(mode="json"),
                }
            if effective_status == "completed" and persist_resume_outputs is not None:
                await persist_resume_outputs(session)
            if job is not None:
                await project_job_terminal(session, run, job)
            await persist_run_metrics_and_usage(
                session,
                run=run,
                snapshot=metrics_snapshot,
                model_name=model_name,
                llm_credential_scope=llm_credential_scope,
            )
            await session.commit()
        except ValueError:
            await session.rollback()
            logger.error(
                "invalid conversation run transition run_id=%s status=%s",
                run_id,
                effective_status,
                exc_info=not private_chat_diagnostics(),
            )
            raise
    if wait_id is not None:
        from app.services.tool_connection_waits import notify_wait_owners

        async with _tenant_session(tenant) as notice:
            await notify_wait_owners(notice, wait_id)
    return run, effective_status


def _execution_target(
    run_id: uuid.UUID, conversation_id: uuid.UUID, cfg: AgentConfig
) -> RunExecutionTarget:
    if (
        cfg.agent_id is None
        or cfg.thread_id != str(conversation_id)
        or cfg.user_id != str(cfg.org_context.user_id)
    ):
        raise conversation_not_found()
    try:
        agent_id = uuid.UUID(cfg.agent_id)
    except ValueError:
        raise conversation_not_found() from None
    return RunExecutionTarget(
        run_id, RunConversationTarget(conversation_id, agent_id, cfg.org_context)
    )


async def _transition_to_running(
    target: RunExecutionTarget,
    *,
    worker_instance_id: str,
    start: bool = True,
    require_owner_fence: bool = False,
    recovery_config: AgentConfig | None = None,
    connection_tools: Sequence[Mapping[str, Any]] = (),
    recovery_model_attempt_limit: int | None = None,
    room_clock_id: uuid.UUID | None = None,
    room_news: tuple[uuid.UUID, uuid.UUID] | None = None,
    room_peer_stamp: str | None = None,
    connection_skipped: Sequence[Mapping[str, Any]] = (),
) -> tuple[ConversationRun | None, bool]:
    """``queued -> running`` 전이 시도. ``(run, started)`` 반환.

    ``connection_skipped``: optional tools the run starts without, kept on the run.

    cancel API 가 워커 기동 전에 ``queued -> canceling`` 을 커밋했거나 sweep 이
    먼저 terminal 로 보냈을 수 있다. 이때 무조건 전이하면 ``ValueError`` 가
    runtime failure 로 오분류되므로(canceled 가 failed 로 보임), 상태 판정과
    전이를 row lock 아래에서 함께 수행하고 시작 불가 사유는 호출자가 현재
    status 로 분기한다.
    """
    async with _tenant_session(target.conversation.context) as session:
        try:
            await load_agent_tree_for_execution(
                session,
                AgentExecutionTarget(
                    target.conversation.agent_id,
                    target.conversation.context,
                    run=True,
                ),
            )
        except AppError:
            if isinstance(target.conversation.context, RoomExecutionContext):
                raise
            run = await session.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == target.run_id,
                    ConversationRun.conversation_id == target.conversation.conversation_id,
                    ConversationRun.agent_id == target.conversation.agent_id,
                    owned_run_predicate(target.conversation.context),
                )
                .with_for_update()
                .execution_options(populate_existing=True, autoflush=False)
            )
            if run is None or not run.is_active:
                return run, False
            if run.status == "queued":
                await conversation_run_service.request_cancel_run(
                    session, run, reason="authority_revoked"
                )
                await session.commit()
            return None, False
        run = await lock_executable_run(session, target)
        if run is None:
            return None, False
        if run.status != "queued" or not start:
            return run, False
        from app.services.conversation_goal_worker import automatic_run_can_start

        if not await automatic_run_can_start(session, run, target.conversation.context):
            return run, False
        if isinstance(target.conversation.context, RoomExecutionContext) and supports_room_controls(
            target.conversation.context.control_version
        ):
            from app.agent_runtime.room_clock_approval import bind_run_clock
            from app.agent_runtime.room_peer_tool import bind_run_peers
            from app.services.room_run_news_selection import bind_configured_room_news

            bind_run_peers(run, room_peer_stamp)
            bind_run_clock(run, room_clock_id)
            await bind_configured_room_news(session, run, target.conversation.context, room_news)
        await conversation_run_service.transition_run(
            session,
            run,
            "running",
            worker_instance_id=worker_instance_id,
        )
        requirements.record_skipped(run, connection_skipped)
        if connection_tools:
            from app.authz.connection_pins import remember_profiles

            remember_profiles(run, connection_tools)
        if (
            recovery_config is not None
            and "moldy_turn_references" not in (run.metadata_json or {})
            and run.source in {"chat", "start"}
            and run.runtime_materialized_at is None
            and run.org_id
            and run.tenant_id
        ):
            configure_run_steering(run, recovery_config)
            if pin_recovery_digest(run, recovery_config):
                if recovery_config.attachment_inputs is not None:
                    run.metadata_json = {**(run.metadata_json or {}), ATTACHMENT_LOADER: 1}
                if recovery_model_attempt_limit is not None:
                    run.recovery_model_attempts = new_model_attempt_budget(
                        recovery_model_attempt_limit
                    )
                require_owner_fence = True
        if run.execution_contract_version:
            require_owner_fence = True
        if require_owner_fence or isinstance(target.conversation.context, RoomExecutionContext):
            claim_run_owner(run, worker_instance_id)
        waited = await waiting_since(session, run)
        await session.commit()
        if waited is not None and run.started_at is not None:
            record_wait(run, waited, run.started_at)
        return run, True


def _heartbeat_interval_seconds() -> float:
    from app.conversation_runs.site import serving_runs

    stale = settings.chat_run_stale_after_seconds
    if serving_runs():
        stale = min(stale, settings.chat_run_job_lease_seconds)
    return max(1.0, min(30.0, stale / 3))


def _enrolled_heartbeat_seconds(general: float) -> float:
    """An enrolled run is taken over sooner than other runs go stale: beat within a third."""
    from app.chat_recovery.timing import takeover_seconds

    return min(general, max(1.0, takeover_seconds() / 3))


async def _heartbeat_until_terminal(
    run_id: uuid.UUID, registry: RunTaskRegistry, tenant: TenantScoped
) -> None:
    """I-06: the run's own company session (the run belongs to its conversation's company)."""
    interval = worker_attr("_heartbeat_interval_seconds")()
    next_heartbeat = time.monotonic()

    async def poll() -> float | None:
        nonlocal next_heartbeat
        async with _tenant_session(tenant) as session:
            fence = current_run_fence()
            if fence is not None:
                try:
                    run = await lock_run_fence(session, fence, allow_canceling=True)
                except RunOwnershipLost:
                    registry.request_cancel(run_id, reason="ownership_lost")
                    return None
            else:
                run = (
                    await session.execute(
                        select(
                            ConversationRun.status,
                            ConversationRun.is_active,
                            ConversationRun.cancel_reason,
                        ).where(ConversationRun.id == run_id)
                    )
                ).one_or_none()
            if run is None or not run.is_active:
                if run is not None:
                    registry.request_cancel(run_id, reason="stop")
                return None
            if run.status == "canceling":
                reason = (
                    cast(CancelReason, run.cancel_reason)
                    if run.cancel_reason in {"stop", "steer", "shutdown"}
                    else "stop"
                )
                registry.request_cancel(run_id, reason=reason)
                return None
            if time.monotonic() >= next_heartbeat:
                alive = await conversation_run_service.heartbeat_run(session, run_id)
                await session.commit()
                if not alive:
                    return None
                next_heartbeat = time.monotonic() + (
                    interval if fence is None else _enrolled_heartbeat_seconds(interval)
                )
        return next_heartbeat

    await observe_run_state(run_id, poll, poll_seconds=_CANCEL_POLL_SECONDS)


async def _persist_shutdown_intent(run_ids: list[uuid.UUID | RunFence]) -> None:
    """Platform by design: one shutdown write for this worker's runs of every company."""
    if not run_ids:
        return
    async with _session_factory()() as session:
        for ownership in run_ids:
            if isinstance(ownership, RunFence):
                try:
                    run = await lock_run_fence(session, ownership)
                except RunOwnershipLost:
                    continue
            else:
                run = await session.get(ConversationRun, ownership, with_for_update=True)
                if run is not None and run.owner_generation > 0:
                    continue
            if run is not None and run.status in {"queued", "running"}:
                await conversation_run_service.request_cancel_run(
                    session,
                    run,
                    reason="shutdown",
                )
        await session.commit()
