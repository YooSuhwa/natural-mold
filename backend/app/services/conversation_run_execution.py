"""Owned conversation run execution body (Task 10 I4 worker split)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from functools import partial
from typing import Any

from app.agent_runtime.attachment_contract import watch_document_hold
from app.agent_runtime.goal_sandbox_scope import goal_sandbox_scope
from app.agent_runtime.journal_continuity import committed_journal_scope
from app.agent_runtime.openai_prompt_cache import conversation_prompt_cache
from app.agent_runtime.run_error_codes import protected_stream_error, run_error_code
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.run_metrics_types import TerminalRunState
from app.agent_runtime.runtime.connection_guard_items import watch_refused_connections
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.stream_error_messages import public_stream_error_message
from app.agent_runtime.streaming import StreamErrorRecord
from app.approvals.recording import record_interrupted_run_best_effort
from app.approvals.waiters import persist_completed_outputs, settle_best_effort
from app.authz.worker_conversation_scope import WorkerConversationTarget
from app.chat_recovery.fence import (
    ExecutionAuthorityUnavailable,
    ExecutionPermissionChanged,
    main_view_scope,
)
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.history_ids import historical_input_scope, saved_history_scope
from app.conversation_runs.commands import is_legacy
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.guardrails.history import RefusedTurnInputs, watch_refused_input
from app.models.conversation_run import ConversationRun
from app.observability.conversation_privacy import (
    conversation_trace_scope,
    protect_chat_observability,
)
from app.services import conversation_stream_service as stream_service
from app.services.ag_ui_fork_branch import tracks_fork_branch
from app.services.ag_ui_history_input_ids import answers_saved_question, is_receipted_input
from app.services.ag_ui_start_effects import materialize_builder_attachments
from app.services.conversation_run_delivery import (
    _audit_action_for_terminal_status,
    _forget_refused_input,
    _publish_error,
    _publish_message_end,
    _publish_stale,
    _publish_yielded_chunk_if_needed,
    _record_run_audit,
    _redact_run_error_message,
    _trace_status_for_run,
)
from app.services.conversation_run_fence import (
    RunFence,
    RunOwnershipLost,
    fence_for_run,
    run_fence_scope,
)
from app.services.conversation_run_owned_start import prepare_owned_start
from app.services.conversation_run_steer_rollover import settle_terminal_steers
from app.services.conversation_run_task_registry import (
    RunTaskRegistry,
    _tenant_session,
    worker_attr,
)
from app.services.conversation_run_terminal_delivery import OwnerTerminalDelivery
from app.services.conversation_run_transitions import _execution_target
from app.services.conversation_stream_service import StreamCtx
from app.services.goal_sandbox_runner import run_if_eligible as run_goal_sandbox
from app.services.partial_model_output import PARTIAL_STREAM_ERROR, capture_partial_output
from app.services.room_queue_binding import room_start_deferred
from app.services.room_work_budget import RoomBudgetExceeded
from app.services.run_feature_settings import PROMPT_CACHE, configure_run_steering, run_feature
from app.services.stream_attempt_owner import stream_attempt_owner
from app.services.tool_connection_wait_open import record_checkpoint_wait
from app.services.tool_request_plan import UNPLANNED
from app.team.withdrawn import leave_out

logger = logging.getLogger("app.services.conversation_run_worker")

AgentStreamExecutor = Callable[..., AsyncGenerator[str, None]]


async def _settle_personal_conversation(
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    cfg: AgentConfig,
    *,
    has_goal: bool,
    protected: bool,
) -> None:
    if cfg.room_execution is not None:
        return
    from app.conversation_messages.service import reply_after_run

    await settle_terminal_steers(
        _tenant_session, conversation_id=conversation_id, run_id=run_id, context=cfg.org_context
    )
    if has_goal:
        from app.services.conversation_goal_worker import reconcile_committed_goal

        try:
            await reconcile_committed_goal(run_id, conversation_id, cfg.org_context)
        except Exception:
            logger.error("goal decision pending recovery run_id=%s", run_id, exc_info=not protected)
    await reply_after_run(run_id, cfg.org_context)


async def _enter_fence(
    scopes: contextlib.ExitStack, fence: RunFence, run: ConversationRun, *, again: bool
) -> RunFence:
    """Act as the owner of ``run`` from here on, with what it leaves out settled first."""
    scopes.enter_context(run_fence_scope(fence))
    fence = await leave_out(fence, run, again=again)
    scopes.enter_context(run_fence_scope(fence))
    if fence.main_tool_owner is not None or fence.main_view is not None:
        from app.agent_runtime.moldy_platform import main_tools_scope
        from app.services.moldy_platform import read

        scopes.enter_context(main_tools_scope(fence, read))
    return fence


async def _run_conversation(
    *,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    cfg: AgentConfig,
    user: CurrentUser,
    input_payload: Any,
    moldy_source: str,
    executor_fn: AgentStreamExecutor,
    ctx: StreamCtx,
    registry: RunTaskRegistry,
    attachment_ids: list[uuid.UUID] | None = None,
    config_transform: Callable[[AgentConfig], AgentConfig] | None = None,
    recovery_fence: RunFence | None = None,
) -> None:
    from app.services import prepared_conversation_start as prepared_start

    metrics_started_at = time.monotonic()
    run_metrics = (
        RunMetricsAccumulator(started_at=None, complete_event_capture=False)
        if recovery_fence is not None
        else RunMetricsAccumulator(started_at=metrics_started_at)
    )
    final_status: TerminalRunState = "completed"
    failure: Exception | None = None
    error_code: str | None = None
    connection: list[dict[str, Any]] = []
    refused_connections: list[dict[str, Any]] = []
    error_message: str | None = None
    interrupt_id: str | None = None
    heartbeat_task: asyncio.Task[None] | None = None
    compat_seq = 0
    finalize_needed = recovery_fence is not None
    workerless_cancel_before_start = False
    rejected_before_start = False
    has_goal_attempt = False
    private_callbacks = cfg.room_execution is None

    async def notify_terminal(notification: Awaitable[None]) -> None:
        nonlocal private_callbacks
        try:
            await notification
        except (ExecutionPermissionChanged, ExecutionAuthorityUnavailable):
            private_callbacks = False

    defer_terminal_delivery = False
    require_owned_cancel = False
    refused_input = RefusedTurnInputs()
    terminal_delivery = OwnerTerminalDelivery(
        run_id=ctx.run_id,
        broker=ctx.broker,
        persist_callback=ctx.persist_cb,
        trace_sink=ctx.trace_sink,
    )
    run_audit = partial(_record_run_audit, user=user, tenant=cfg.org_context)
    protected = protect_chat_observability(cfg, source=moldy_source)
    start: prepared_start.PreparedRunStart | None = None
    owner_context = contextlib.ExitStack()
    fence = recovery_fence
    owner_context.enter_context(run_fence_scope(fence))
    run_audit = partial(_record_run_audit, user=user, tenant=cfg.org_context)
    try:
        if moldy_source == "resume" and cfg.org_context is not None:
            from app.approvals.asked_calls import asked_cards_scope, load_asked_cards

            async with _tenant_session(cfg.org_context) as session:
                cards = await load_asked_cards(
                    session, str(conversation_id), cfg.org_context, cfg.checkpoint_id
                )
            owner_context.enter_context(asked_cards_scope(cards))
        start, cfg, input_payload = await prepare_owned_start(
            run_id=run_id,
            conversation_id=conversation_id,
            cfg=cfg,
            user=user,
            input_payload=input_payload,
            moldy_source=moldy_source,
            executor_fn=executor_fn,
            attachment_ids=attachment_ids,
            config_transform=config_transform,
            worker_instance_id=registry.worker_instance_id,
            started_at=metrics_started_at,
            recovery_fence=recovery_fence,
        )
        protected = protect_chat_observability(cfg, source=moldy_source)
        run, started = start.run, start.started
        if started and run is not None:
            from app.agent_runtime.basic_tools import basic_tools_scope

            owner_context.enter_context(basic_tools_scope(run.metadata_json))
            owner_context.enter_context(main_view_scope(run, cfg))
        if started and run is not None and run.owner_generation > 0:
            fence = fence_for_run(run)
            if fence.contract_version is not None or fence.main_view is not None:
                fence = fence.with_config(cfg)
            ctx.broker.owner_generation = fence.generation
            finalize_needed = True
            fence = await _enter_fence(owner_context, fence, run, again=recovery_fence is not None)
            registry.bind_fence(fence)
        if run is None:
            logger.warning("conversation run vanished before worker start run_id=%s", run_id)
            finalize_needed = False
            return
        finalize_needed = True
        if not started:
            if run.status == "canceling" and run.worker_instance_id is None:
                final_status = "canceled"
                workerless_cancel_before_start = True
                await notify_terminal(_publish_message_end(ctx, status="canceled"))
            else:
                logger.warning(
                    "conversation run not startable run_id=%s status=%s",
                    run_id,
                    run.status,
                )
                finalize_needed = False
            return
        owner_context.enter_context(conversation_trace_scope(cfg, source=moldy_source))
        if (
            cfg.conversation_gate is not None
            and cfg.conversation_gate.mode != "off"
            and cfg.run_path == "chat"
        ):

            async def prove_input(ident: uuid.UUID) -> bool:
                async with _tenant_session(cfg.org_context) as session:
                    return await is_receipted_input(
                        session, cfg.org_context, conversation_id, ident
                    )

            owner_context.enter_context(
                historical_input_scope(prove_input, tenant_id=cfg.org_context.tenant_id)
            )
            async with _tenant_session(cfg.org_context) as session:
                repeated = await answers_saved_question(session, run)
            owner_context.enter_context(saved_history_scope(repeated))
        if cfg.runtime_profile == "skill_builder" and attachment_ids:
            async with _tenant_session(cfg.org_context) as session:
                await materialize_builder_attachments(
                    session,
                    target=_execution_target(run_id, conversation_id, cfg),
                    cfg=cfg,
                    worker_instance_id=registry.worker_instance_id,
                    attachment_ids=attachment_ids,
                )
        owner_context.enter_context(
            committed_journal_scope(
                str(run.id),
                enabled=is_legacy(run.metadata_json)
                or (run.metadata_json or {}).get("ag_ui_projection_version") == "1",
            )
        )
        await run_audit(action="conversation.run_start", run=run, status="running")
        heartbeat_task = asyncio.create_task(
            worker_attr("_heartbeat_until_terminal")(run_id, registry, cfg.org_context),
            name=f"conversation-run-heartbeat-{run_id}",
        )
        if recovery_fence is None:
            run_metrics = start.run_metrics or await worker_attr("_prepare_run_metrics")(
                conversation_id=conversation_id,
                cfg=cfg,
                started_at=metrics_started_at,
                moldy_source=moldy_source,
            )

        stream_kwargs = ctx.as_stream_kwargs()
        stream_kwargs["broker"] = terminal_delivery
        stream_kwargs["persist_callback"] = terminal_delivery.persist
        stream_kwargs["run_metrics"] = run_metrics
        stream_kwargs["artifact_recorder"] = stream_service.build_artifact_recorder(
            conversation_id=conversation_id,
            cfg=cfg,
            user=user,
            run_id=ctx.run_id,
            output_dir=prepared_start.lease_output_dir(start),
        )
        configure_run_steering(run, cfg)
        cfg.unplanned_skills = (run.metadata_json or {}).get("skill_policy_mode") == UNPLANNED
        cache_enabled = run_feature(run, PROMPT_CACHE)
        with (
            conversation_prompt_cache(
                cfg.org_context, conversation_id, run_path=cfg.run_path, enabled=cache_enabled
            ),
            goal_sandbox_scope(str(run_id), run_goal_sandbox),
            stream_attempt_owner(_execution_target(run_id, conversation_id, cfg), registry),
            watch_refused_input() as refused_input,
            watch_document_hold() as document_errors,
            watch_refused_connections(refused_connections)
            if private_callbacks and requirements.card_enabled()
            else contextlib.nullcontext(),
        ):
            async for chunk in (start.executor or executor_fn)(
                cfg,
                input_payload,
                moldy_source=moldy_source,
                **stream_kwargs,
            ):
                if fence is None:
                    compat_seq = _publish_yielded_chunk_if_needed(
                        ctx, chunk, compat_seq, broker=terminal_delivery
                    )
        defer_terminal_delivery = True

        if ctx.has_stream_error():
            final_status = "failed"
            if protected:
                for index, record in enumerate(ctx.error_sink):
                    safe = protected_stream_error(record.error)
                    ctx.error_sink[index] = StreamErrorRecord(safe, str(safe))
            record = ctx.error_sink[0]
            error_code = run_error_code(record.error, "stream_error")
            error_message = _redact_run_error_message(record.message or "", cfg.secret_values)
            logger.error(
                "conversation run stream failed run_id=%s error_code=%s",
                run_id,
                error_code,
                exc_info=None if protected else record.error,
            )
        elif document_errors:
            final_status = "failed"
            error_code = "document_input_incomplete"
            error_message = document_errors[0]
        elif worker_attr("has_interrupt_events")(ctx.trace_sink):
            final_status = "interrupted"
            interrupt_id = worker_attr("interrupt_id_from_events")(ctx.trace_sink)
    except (ExecutionPermissionChanged, ExecutionAuthorityUnavailable) as error:
        registry.mark_finishing(run_id)
        rejected_before_start = start is None and fence is None
        finalize_needed = True
        private_callbacks = False
        final_status = "failed"
        if isinstance(error, ExecutionAuthorityUnavailable):
            error_code = "authority_unavailable"
            error_message = (
                "실행 권한을 확인할 수 없어 작업을 중단했습니다. 잠시 후 다시 시도해 주세요."
            )
        else:
            error_code = "authority_revoked"
            error_message = "실행 권한이 변경되어 작업을 중단했습니다."
    except RunOwnershipLost:
        require_owned_cancel = (
            fence is not None and registry.cancel_reason(run_id) != "ownership_lost"
        )
        finalize_needed = require_owned_cancel
        if require_owned_cancel:
            final_status = "canceled"
            defer_terminal_delivery = True
    except asyncio.CancelledError:
        cancel_reason = registry.cancel_reason(run_id)
        if cancel_reason == "ownership_lost":
            finalize_needed = False
        elif cancel_reason == "shutdown":
            final_status = "stale"
            error_code = "worker_shutdown"
            error_message = "Application shutdown canceled the run before completion."
            await notify_terminal(_publish_stale(ctx, reason="worker_shutdown"))
        else:
            final_status = "canceled"
            await notify_terminal(_publish_message_end(ctx, status="canceled"))
    except Exception as exc:
        room_prestart = start is None and fence is None and cfg.room_execution is not None
        if room_prestart and isinstance(exc, AppError) and room_start_deferred(exc):
            return
        registry.mark_finishing(run_id)
        final_status = "failed"
        if isinstance(exc, GateRejected):
            protected = True
        failure = protected_stream_error(exc) if protected else exc
        rejected_before_start = (
            start is None and fence is None and isinstance(failure, GateRejected)
        ) or (room_prestart and isinstance(exc, (AppError, RoomBudgetExceeded)))
        finalize_needed = (
            finalize_needed
            or rejected_before_start
            or isinstance(exc, prepared_start.PreparedStartError)
        )
        error_code = run_error_code(failure, "runtime_error")
        needed = None if protected else requirements.connection_error(exc)
        if needed is not None:
            error_code, connection = needed.code, requirements.requirements_of(needed)
        if room_prestart and isinstance(exc, AppError) and exc.status in {403, 404}:
            error_code = "authority_revoked"
        error_message = _redact_run_error_message(
            public_stream_error_message(failure), cfg.secret_values
        )
        logger.error("conversation run worker failed run_id=%s", run_id, exc_info=not protected)
        if not rejected_before_start:
            await notify_terminal(_publish_error(ctx, "에이전트 실행 중 오류가 발생했습니다."))
    finally:
        registry.mark_finishing(run_id)
        await prepared_start.release_unclaimed(start)
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.error(
                    "run heartbeat ended unexpectedly run_id=%s", run_id, exc_info=not protected
                )

        if defer_terminal_delivery:
            terminal_delivery.remove_staged_terminal_from_trace()

        async def _finalize_trace_for_status(
            effective_status: TerminalRunState,
        ) -> None:
            try:
                await stream_service.finalize_trace(
                    conversation_id,
                    ctx.run_id,
                    ctx.trace_sink,
                    ctx.msg_id_sink,
                    ctx.langfuse_sink,
                    success=effective_status == "completed",
                    status=_trace_status_for_run(effective_status),
                    run_status=effective_status,
                    tenant=ctx.tenant,
                )
            except RunOwnershipLost:
                raise
            except Exception:
                logger.error(
                    "conversation run trace finalization failed run_id=%s",
                    run_id,
                    exc_info=not protected,
                )

        terminal_status_committed = False
        team_wait = False

        async def _finalize_run_status() -> TerminalRunState:
            nonlocal has_goal_attempt, terminal_status_committed, team_wait
            sealed_fork = (
                moldy_source in {"edit", "regenerate"}
                and start is not None
                and tracks_fork_branch(start.run)
            )
            try:
                final_run, effective_status = await worker_attr("_transition")(
                    run_id,
                    final_status,
                    **({"require_unstarted": True} if rejected_before_start else {}),
                    **({"require_owned_cancel": True} if require_owned_cancel else {}),
                    error_code=error_code,
                    error_message=error_message,
                    connection=connection,
                    **({"connection_refused": refused_connections} if refused_connections else {}),
                    interrupt_id=interrupt_id,
                    cancellation_ack_worker_id=registry.worker_instance_id,
                    allow_workerless_cancellation_ack=workerless_cancel_before_start,
                    run_metrics=run_metrics,
                    model_name=getattr(cfg, "model_name", "unknown"),
                    tenant=cfg.org_context,
                    **(
                        {"fork_target": WorkerConversationTarget(conversation_id, cfg.org_context)}
                        if sealed_fork
                        else {}
                    ),
                    **(
                        {"retry_target": WorkerConversationTarget(conversation_id, cfg.org_context)}
                        if connection and private_callbacks
                        else {}
                    ),
                    llm_credential_scope=getattr(cfg, "llm_credential_scope", None),
                    **(
                        {
                            "partial_output": capture_partial_output(
                                ctx.trace_sink,
                                run_id=ctx.run_id,
                                thread_id=str(conversation_id),
                                secret_values=cfg.secret_values,
                            )
                        }
                        if final_status == "failed" and error_code == PARTIAL_STREAM_ERROR
                        else {}
                    ),
                    **(
                        {
                            "persist_resume_outputs": partial(
                                persist_completed_outputs,
                                run_id,
                                cfg.org_context,
                                cfg.secret_values,
                            )
                        }
                        if private_callbacks and moldy_source == "resume"
                        else {}
                    ),
                    terminal_event_for_status=(
                        lambda status: terminal_delivery.terminal_events_for_status(status)[1]
                    )
                    if defer_terminal_delivery
                    else None,
                )
                terminal_status_committed = final_run is not None
                team_wait = bool(
                    final_run is not None and (final_run.metadata_json or {}).get("team_reply_wait")
                )
                has_goal_attempt = final_run is not None and bool(
                    (final_run.metadata_json or {}).get("goal_attempt_id")
                )
                if final_run is not None and defer_terminal_delivery:
                    live_terminal, persisted_terminal = (
                        terminal_delivery.terminal_events_for_status(effective_status)
                    )
                    terminal_delivery.publish_terminal(live_terminal, persisted_terminal)
                action = _audit_action_for_terminal_status(effective_status)
                if final_run is not None and action is not None:
                    await run_audit(action=action, run=final_run, status=effective_status)
                if not sealed_fork:
                    await worker_attr("_activate_latest_branch_leaf_if_needed")(
                        target=WorkerConversationTarget(conversation_id, cfg.org_context),
                        moldy_source=moldy_source,
                        final_status=effective_status,
                    )
            except RunOwnershipLost:
                raise
            except Exception:
                if fence is not None or rejected_before_start:
                    raise
                logger.error(
                    "conversation run status finalization failed run_id=%s",
                    run_id,
                    exc_info=not protected,
                )
                return final_status
            return effective_status

        try:
            if finalize_needed:
                effective_status = final_status
                commit_first = (
                    fence is not None or final_status == "interrupted" or rejected_before_start
                )
                if commit_first:
                    effective_status = await _finalize_run_status()
                    if rejected_before_start and terminal_status_committed:
                        await notify_terminal(
                            _publish_error(ctx, "에이전트 실행 중 오류가 발생했습니다.")
                        )
                    if effective_status == "interrupted" and not team_wait:
                        await record_interrupted_run_best_effort(
                            run_id, cfg.org_context, secret_values=cfg.secret_values
                        )
                        await record_checkpoint_wait(run_id, cfg.org_context)

                await _finalize_trace_for_status(effective_status)

                if not commit_first:
                    effective_status = await _finalize_run_status()
                if (
                    private_callbacks
                    and terminal_status_committed
                    and effective_status == "completed"
                    and moldy_source == "chat"
                ):
                    from app.services.ag_ui_prepared_display import prepare_run_display_best_effort

                    await prepare_run_display_best_effort(conversation_id, run_id, cfg.org_context)
                if private_callbacks and moldy_source == "resume" and terminal_status_committed:
                    await settle_best_effort(
                        run_id,
                        effective_status,
                        cfg.org_context,
                        cfg.secret_values,
                        completed_outputs_committed=effective_status == "completed",
                    )

                if refused_input or refused_input.steer_message_ids:
                    try:
                        await _forget_refused_input(
                            WorkerConversationTarget(conversation_id, cfg.org_context),
                            run_id,
                            refused_input[-1] if refused_input else None,
                            refused_input.steer_message_ids,
                        )
                    except Exception:
                        logger.error(
                            "refused input cleanup failed run_id=%s", run_id, exc_info=not protected
                        )

                if attachment_ids:
                    try:
                        await worker_attr("_backfill_turn_attachments")(
                            WorkerConversationTarget(conversation_id, cfg.org_context),
                            attachment_ids,
                        )
                    except Exception:
                        logger.error(
                            "attachment message_id backfill failed run_id=%s",
                            run_id,
                            exc_info=not protected,
                        )

        except RunOwnershipLost:
            failure = None
            finalize_needed = False
        except Exception:
            if fence is None and not rejected_before_start:
                raise
            finalize_needed = False
            logger.error(
                "fenced chat finalization deferred run_id=%s", run_id, exc_info=not protected
            )
        finally:
            owner_context.close()

        await prepared_start.remove_lease_run_root(start)
        ctx.broker.close(error=failure)
        registry.discard(run_id)
        if finalize_needed:
            from app.services.conversation_run_queue_worker import (
                dispatch_next_for_conversation,
            )

            await _settle_personal_conversation(
                run_id, conversation_id, cfg, has_goal=has_goal_attempt, protected=protected
            )
            if cfg.independent_job:
                from app.async_tasks.results import deliver_after_run
                from app.async_tasks.slots import release_after_run

                await release_after_run(run_id, cfg.org_context)
                await deliver_after_run(run_id, cfg.org_context)
            await dispatch_next_for_conversation(conversation_id)
