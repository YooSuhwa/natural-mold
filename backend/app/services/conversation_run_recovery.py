"""Transfer an enrolled ordinary chat between workers under the execution gateway."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.basic_tools import basic_tools_scope
from app.agent_runtime.run_error_codes import ROOM_BUDGET_RUN_CODES, run_error_code
from app.agent_runtime.runtime.prompts import recovery_prompt_time
from app.authz.conversation_run_scope import (
    RunConversationTarget,
    RunExecutionTarget,
    lock_executable_run,
)
from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.identity import (
    ATTACHMENT_LOADER,
    recovery_digest_version,
    recovery_pin_matches,
)
from app.chat_recovery.receipts import AUTH_REJECTED
from app.chat_recovery.timing import takeover_before
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs.site import runs_held_by_workers
from app.credentials.run_resolution import (
    credentials_as_stored,
    credentials_refreshed_or_as_stored,
    credentials_unrefreshed,
)
from app.database import SessionTenant, tenant_session
from app.exceptions import AppError
from app.guardrails.pinning import (
    admission_policy_for_run,
    guardrails_for_takeover,
    queue_admission_policy,
)
from app.jobs import wake
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.user import User
from app.services.audit_service import record_event
from app.services.chat.attachment_inputs import (
    model_supports_vision,
    named_working_document,
    scoped_attachment_loader,
)
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_run_creation_persistence import finalize_run_outputs_for_status
from app.services.conversation_run_fence import claim_run_owner
from app.services.conversation_run_prepared_denied_recovery import lock_orphan_for_terminal_status
from app.services.conversation_run_queue_worker_metadata import queue_current_user
from app.services.conversation_run_recovery_checkpoint import (
    RecoveryCheckpointBlocked,
    continue_recovery_stream,
    resolve_recovery_checkpoint,
)
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_task_registry import RunTaskRegistry
from app.services.conversation_run_worker import get_run_task_registry, start_conversation_run
from app.services.room_work_budget import RoomBudgetExceeded
from app.services.run_feature_settings import configure_run_steering
from app.services.run_model_routing import routed_model_id

logger = logging.getLogger(__name__)
type SessionFactory = Callable[[], AsyncSession]


@dataclass(frozen=True, slots=True)
class _Candidate:
    id: uuid.UUID
    conversation_id: uuid.UUID
    agent_id: uuid.UUID | None
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    org_id: uuid.UUID
    generation: int
    conversation_source: str


def _matches(run: ConversationRun | None, row: _Candidate, stale_before: datetime) -> bool:
    return bool(
        run is not None
        and run.is_active
        and run.status in ("running", "canceling")
        and run.owner_generation == row.generation
        and run.owner_token is not None
        and run.org_id == row.org_id
        and run.tenant_id == row.tenant_id
        and run.user_id == row.user_id
        and run.conversation_id == row.conversation_id
        and run.agent_id == row.agent_id
        and run.runtime_materialized_at is None
        and (run.heartbeat_at or run.started_at or run.created_at) <= stale_before
    )


async def _audit(db: AsyncSession, run: ConversationRun, *, reason: str | None = None) -> None:
    await record_event(
        db,
        action="conversation.run_recovery_blocked" if reason else "conversation.run_recovered",
        actor_type="system",
        owner_user_id=run.user_id,
        target_owner_user_id=run.user_id,
        target_type="conversation",
        target_id=run.conversation_id,
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        outcome="skipped" if reason else "success",
        reason_code=reason,
        run_id=run.id,
        metadata={
            "owner_generation": run.owner_generation,
            "recovery_attempts": run.recovery_attempts,
            "external_effect_unconfirmed": reason == "recovery_effect_unconfirmed",
        },
    )


async def _stop(
    db: AsyncSession, run: ConversationRun, code: str, *, authorized: bool = True
) -> None:
    """Preserve partial output and hold pending work for a person's review."""
    if code not in ROOM_BUDGET_RUN_CODES and code != "quota_exceeded":
        parent = await db.get(Conversation, run.conversation_id)
        if parent is not None:
            parent.queue_paused = True
            parent.queue_paused_at = parent.queue_paused_at or utc_now_naive()
    queued = await db.scalar(
        select(ConversationRunInput)
        .where(ConversationRunInput.run_id == run.id, ConversationRunInput.status == "claimed")
        .with_for_update()
    )
    if queued is not None:
        queued.status = "failed"
        queued.revision += 1
    await transition_run(db, run, "failed", error_code=code, error_message=code)
    if authorized:
        await finalize_run_outputs_for_status(db, run, "failed")
    await _audit(db, run, reason=code)
    await db.commit()


async def _external_effect_needs_review(db: AsyncSession, run_id: uuid.UUID, *, room: bool) -> bool:
    """A write whose effect is unknown; ``auth_rejected`` had none.

    ``room``: any write counts. It also does in a run that never pinned a takeover, such as
    one resumed by an approval: a retry could repeat it.
    """
    receipt = ConversationRunToolReceipt
    query = select(receipt.tool_call_id).where(
        receipt.run_id == run_id, receipt.effect_kind != "read", receipt.status != AUTH_REJECTED
    )
    if not room:
        query = query.where(receipt.status == "started")
    return await db.scalar(query.limit(1)) is not None


async def _require_room_recovery_admission(
    db: AsyncSession, run: ConversationRun, context: OrgContext
) -> GatePolicy:
    if (
        not isinstance(context, RoomExecutionContext)
        or context.run_id != run.id
        or context.input_id is None
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    item = await db.scalar(
        select(ConversationRunInput)
        .where(
            ConversationRunInput.id == context.input_id,
            ConversationRunInput.run_id == run.id,
            ConversationRunInput.status == "claimed",
        )
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    policy = await queue_admission_policy(db, item, context, conversation_source=ROOM_SOURCE)
    if policy is None or policy != admission_policy_for_run(run.metadata_json, context.tenant_id):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return policy


async def _recover(
    row: _Candidate,
    *,
    stale_before: datetime,
    registry: RunTaskRegistry,
    session_factory: SessionFactory,
    company_session: Callable[[SessionTenant], AsyncSession],
) -> bool:
    scope = SessionTenant(tenant_id=row.tenant_id, user_id=row.user_id)
    room = row.conversation_source == ROOM_SOURCE
    async with company_session(scope) as db:
        stop_code = "recovery_authority_revoked"
        try:
            if room:
                from app.authz.room_execution_scope import room_context_for_run

                context = await room_context_for_run(
                    db, row.id, conversation_id=row.conversation_id
                )
            else:
                context = await resolve_conversation_actor(db, row.conversation_id, row.user_id)
            if row.agent_id is None:
                run = None
            else:
                target = RunExecutionTarget(
                    row.id, RunConversationTarget(row.conversation_id, row.agent_id, context)
                )
                run = await lock_executable_run(db, target)
        except RoomBudgetExceeded as error:
            stop_code = run_error_code(error, stop_code)
            run = None
        except AppError as error:
            if room and error.status >= 500:
                raise
            run = None
        if run is None:
            await db.rollback()
            terminal_session = company_session(scope) if room else session_factory()
            async with terminal_session as terminal_db:
                lost = await lock_orphan_for_terminal_status(terminal_db, row)
                if lost is not None and _matches(lost, row, stale_before):
                    if room and (
                        lost.status == "canceling"
                        or await _external_effect_needs_review(terminal_db, lost.id, room=True)
                    ):
                        stop_code = "recovery_effect_unconfirmed"
                    await _stop(terminal_db, lost, stop_code, authorized=False)
            return False
        if not _matches(run, row, stale_before):
            return False
        if run.execution_contract_version:
            from app.authz.execution_mode import available, bind_org

            if run.tenant_id and run.org_id:
                await bind_org(db, run.tenant_id, run.org_id)
            if not run.tenant_id or not run.org_id or not available(run.tenant_id, run.org_id):
                await _stop(db, run, "recovery_disabled")
                return False
        if await _external_effect_needs_review(db, run.id, room=room):
            await _stop(db, run, "recovery_effect_unconfirmed")
            return False
        if run.status == "canceling":
            if room:
                await _stop(db, run, "recovery_effect_unconfirmed")
                return False
            await transition_run(
                db, run, "canceled", cancellation_ack_worker_id=run.worker_instance_id
            )
            await finalize_run_outputs_for_status(db, run, "canceled", append_terminal_event=True)
            await db.commit()
            return False
        if room:
            from app.models.room_work_execution import RoomAssignmentRun

            stopped = await db.scalar(
                select(RoomAssignmentRun.stop_code).where(RoomAssignmentRun.run_id == run.id)
            )
            if stopped == "quota_exceeded":
                await _stop(db, run, stopped)
                return False
        if not settings.chat_run_recovery_enabled:
            await _stop(db, run, "recovery_disabled")
            return False
        if run.recovery_attempts >= settings.chat_run_recovery_max_attempts:
            await _stop(db, run, "recovery_limit_reached")
            return False
        room_gate = None
        if room:
            try:
                room_gate = await _require_room_recovery_admission(db, run, context)
            except GateRejected as error:
                if error.status == 503 and error.reason != GateReason.STALE_POLICY:
                    return False
                await _stop(db, run, "recovery_policy_changed", authorized=False)
                return False
        owner = await db.get(User, row.user_id)
        if owner is None or not owner.is_active:
            await _stop(db, run, "recovery_authority_revoked")
            return False
        from app.authz.connection_pins import pinned_profiles, run_profiles

        can_take_over = bool(run.recovery_runtime_digest)
        if not can_take_over and await _external_effect_needs_review(db, run.id, room=True):
            await _stop(db, run, "recovery_effect_unconfirmed")
            return False
        if not can_take_over:
            credentials = credentials_unrefreshed()
        elif recovery_digest_version(run) == 2 and not room:
            credentials = credentials_refreshed_or_as_stored()
        else:
            credentials = credentials_as_stored()
        user = queue_current_user(owner)
        try:
            with (
                credentials,
                pinned_profiles(await run_profiles(db, run) if can_take_over else None),
                recovery_prompt_time(run.started_at),
                basic_tools_scope(run.metadata_json),
            ):
                cfg = await resolve_agent_context(
                    db,
                    row.conversation_id,
                    user,
                    context=context,
                    contract_chat=run.execution_contract_version == 1,
                    connection_mode="raise" if can_take_over or room else "collect",
                    routed_model_id=await routed_model_id(db, run.id),
                    room_text_policy=(
                        room_gate
                        if room_gate is not None and room_gate.surface == "room_text"
                        else None
                    ),
                )
        except RoomBudgetExceeded as error:
            await _stop(
                db, run, run_error_code(error, "recovery_authority_revoked"), authorized=False
            )
            return False
        except (AppError, HTTPException, ValueError) as error:
            if room and isinstance(error, AppError) and error.status >= 500:
                raise
            await _stop(db, run, "recovery_authority_revoked", authorized=False)
            return False
        try:
            pinned = await guardrails_for_takeover(db, run, tenant_id=row.tenant_id)
        except GateRejected:
            pinned = None
        if pinned is None:
            await _stop(db, run, "recovery_policy_changed")
            return False
        cfg = replace(
            cfg,
            guardrail_rules=pinned.rules,
            guardrail_resolved=True,
            tool_risk=pinned.tool_risk,
            legacy_document_approval=pinned.legacy_document_approval,
            conversation_gate=pinned.conversation_gate,
        )
        configure_run_steering(run, cfg)
        if cfg.room_text_only:
            from app.agent_runtime.room_news_connection import (
                configure_room_news,
                selected_room_news,
            )
            from app.agent_runtime.room_text_surface import configure_room_text
            from app.services.room_run_news_selection import bind_configured_room_news

            try:
                configure_room_text(cfg)
                if cfg.room_controls_enabled and (room_context := cfg.room_execution) is not None:
                    from app.agent_runtime.room_peer_tool import (
                        bind_run_peers,
                        configure_room_peers,
                        peer_target_stamp,
                    )

                    if (run.metadata_json or {}).get("room_peer_target_digest") is not None:
                        await configure_room_peers(db, cfg)
                        bind_run_peers(
                            run,
                            peer_target_stamp(room_context.tenant_id, cfg.room_peer_targets),
                            recovering=True,
                        )
                    await configure_room_news(db, cfg)
                    await bind_configured_room_news(
                        db, run, room_context, selected_room_news(cfg.tools_config), recovering=True
                    )
            except GateRejected:
                await _stop(db, run, "recovery_policy_changed", authorized=False)
                return False
            except AppError as error:
                if error.status >= 500:
                    raise
                await _stop(db, run, "recovery_authority_revoked", authorized=False)
                return False
        if (run.metadata_json or {}).get(ATTACHMENT_LOADER) == 1:
            if cfg.room_text_only:
                await _stop(db, run, "recovery_policy_changed", authorized=False)
                return False
            cfg = replace(
                cfg,
                attachment_inputs=scoped_attachment_loader(
                    context,
                    row.conversation_id,
                    run.id,
                    await model_supports_vision(db, cfg.model_id),
                    worked=await named_working_document(
                        db, conversation_id=row.conversation_id, context=context
                    ),
                ),
            )
        if not can_take_over:
            await _stop(db, run, "recovery_checkpoint_unavailable")
            return False
        if (
            not recovery_pin_matches(run, cfg)
            or not (run.metadata_json or {}).get("recovery_preparation_digest")
            or cfg.runtime_policy.policy_hash != run.runtime_policy_hash
        ):
            await _stop(db, run, "recovery_policy_changed")
            return False
        try:
            checkpoint_id = await resolve_recovery_checkpoint(db, run, cfg)
        except RecoveryCheckpointBlocked as exc:
            await _stop(db, run, exc.code)
            return False
        if run.execution_contract_version:
            from app.services.execution_contract.effects import mark_uncertain
            from app.services.skill_handoff import transfer_images

            await transfer_images(db, run)
            await mark_uncertain(db, run.id, run.owner_generation)
        fence = claim_run_owner(run, registry.worker_instance_id)
        run.recovery_attempts += 1
        await wake.announce(db, run.id)
        await _audit(db, run)
        await db.commit()

    try:
        await start_conversation_run(
            run_id=row.id,
            conversation_id=row.conversation_id,
            cfg=replace(cfg, checkpoint_id=checkpoint_id),
            user=user,
            input_payload=None,
            moldy_source="recovery",
            executor_fn=continue_recovery_stream,
            registry=registry,
            recovery_fence=fence,
        )
    except Exception as error:
        logger.exception("could not launch recovered conversation run id=%s", row.id)
        async with company_session(scope) as db:
            current = await lock_orphan_for_terminal_status(db, row)
            if (
                current is not None
                and current.owner_token == fence.owner_token
                and current.status == "running"
            ):
                code = (
                    run_error_code(error, "recovery_launch_failed")
                    if isinstance(error, RoomBudgetExceeded)
                    else "recovery_launch_failed"
                )
                await _stop(db, current, code, authorized=False)
        return False
    return True


async def sweep_recoverable_chat_runs(*, session_factory: SessionFactory) -> None:
    """The leader's short sweep: only enrolled chats, on their own threshold.

    The general stale sweep runs the same takeover on its slower schedule. Both lock the
    run and recheck its owner generation and heartbeat, so one of them takes it over.
    """
    try:
        await recover_stale_chat_runs(
            session_factory=session_factory, stale_before=takeover_before()
        )
    except Exception:
        logger.exception("Chat run recovery sweep failed; will retry next run")


async def recover_stale_chat_runs(
    *,
    session_factory: SessionFactory,
    stale_before: datetime,
    registry: RunTaskRegistry | None = None,
    company_session: Callable[[SessionTenant], AsyncSession] = tenant_session,
    run_id: uuid.UUID | None = None,
) -> int:
    """Take over stale enrolled runs here. ``run_id``: only that run, for the job that holds it.

    A run with an unfinished ``conversation.run`` job belongs to the workers: the sweep
    leaves it for the worker that claims the job next.
    """
    registry = registry or get_run_task_registry()
    async with session_factory() as db:
        query = (
            select(
                ConversationRun.id,
                ConversationRun.conversation_id,
                ConversationRun.agent_id,
                ConversationRun.user_id,
                Conversation.tenant_id,
                Conversation.org_id,
                ConversationRun.owner_generation,
                Conversation.source,
            )
            .join(Conversation, Conversation.id == ConversationRun.conversation_id)
            .where(
                ConversationRun.owner_generation > 0,
                ConversationRun.is_active.is_(True),
                ConversationRun.status.in_(("running", "canceling")),
                ConversationRun.runtime_materialized_at.is_(None),
                func.coalesce(
                    ConversationRun.heartbeat_at,
                    ConversationRun.started_at,
                    ConversationRun.created_at,
                )
                <= stale_before,
            )
            .order_by(ConversationRun.heartbeat_at, ConversationRun.id)
        )
        if run_id is not None:
            query = query.where(ConversationRun.id == run_id)
        candidates = [_Candidate(*row) for row in await db.execute(query)]
        held = (
            set()
            if run_id is not None
            else await runs_held_by_workers(
                db, [candidate.id for candidate in candidates], session_factory
            )
        )
    launched = 0
    for candidate in candidates:
        if candidate.id in registry.active_run_ids() or candidate.id in held:
            continue
        try:
            launched += int(
                await _recover(
                    candidate,
                    stale_before=stale_before,
                    registry=registry,
                    session_factory=session_factory,
                    company_session=company_session,
                )
            )
        except Exception:
            logger.exception("stale chat recovery unavailable id=%s", candidate.id)
    return launched
