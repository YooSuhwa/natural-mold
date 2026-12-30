"""Deliver a committed branch command or approval through its original conversation run."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import partial
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.executor import execute_agent_stream_langgraph, resume_agent_stream_langgraph
from app.agent_runtime.memory_paths import origin_run_path
from app.agent_runtime.runtime_config import AgentConfig
from app.approvals.emergency import refuse_run
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_scope import require_private_conversation, resolve_conversation_actor
from app.authz.independent_job_execution import authorize_independent_job_execution
from app.authz.org_context import OrgContext
from app.authz.run_decisions import fresh_run_decision_scope
from app.chat_recovery.admitted_resume import admitted_resume
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.private_inputs import PrivateInputs, delivery_scope, read_delivery
from app.conversation_runs.jobs import enqueue_run
from app.conversation_runs.site import requires_task_worker, runs_held_by_workers
from app.credentials import connection_requirements as requirements
from app.credentials.oauth_refresh import after_company_keys
from app.credentials.run_resolution import connections_strict, credentials_unrefreshed
from app.database import SessionTenant
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY, admission_policy_for_run
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import DEDICATED_CHAT_SOURCES, Conversation
from app.models.conversation_run import ConversationRun
from app.models.user import User
from app.security.ag_ui_delivery_envelope import (
    DeliveryIdentity,
    InvalidDelivery,
    admit_private_delivery,
    open_delivery,
)
from app.services import chat_service
from app.services import conversation_run_queue_worker as queue_worker
from app.services.ag_ui_delivery_scope import DELIVERY_SOURCES, bound_deliveries
from app.services.connection_resume import resume_left_out, store_connection
from app.services.conversation_branch_service import with_regeneration_guidance
from app.services.conversation_run_queue_worker import (
    _company_of as queue_company_of,
)
from app.services.conversation_run_queue_worker import (
    _company_session as queue_company_session,
)
from app.services.conversation_run_queue_worker import (
    _session_factory as queue_sessions,
)
from app.services.conversation_run_queue_worker_metadata import (
    RUN_TERMINAL_OPTIONS,
    queue_current_user,
)
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_task_registry import (
    RunTaskAlreadyRegisteredError,
    RunTaskRegistry,
)
from app.services.readiness_gate import (
    abandons_run,
    cancels_connection,
    ends_run,
    require_agent_ready,
)
from app.services.regeneration_resume import remember_regeneration
from app.services.run_model_routing import routed_model_id

logger = logging.getLogger(__name__)


async def seal_ag_ui_delivery(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_id: UUID,
    public_run_id: str,
    run_id: UUID,
    source: str,
    parent_run_id: UUID | None,
    checkpoint_id: str,
    payload: object,
    policy: GatePolicy | None = None,
) -> str:
    if (
        source not in DELIVERY_SOURCES
        or not checkpoint_id
        or (source == "resume") != (parent_run_id is not None)
    ):
        raise InvalidDelivery
    identity = DeliveryIdentity(
        context.tenant_id,
        context.org_id,
        context.user_id,
        conversation_id,
        public_run_id,
        run_id,
        source,
        parent_run_id,
        checkpoint_id,
    )
    if policy is not None:
        if (
            not isinstance(payload, dict)
            or policy.tenant_id != context.tenant_id
            or policy.surface != "web_chat"
        ):
            raise InvalidDelivery
        payload = {**payload, "web_policy_version": policy.version}
    return await admit_private_delivery(db, identity, payload)


@dataclass(slots=True)
class _Dispatch:
    run: ConversationRun
    user: CurrentUser
    cfg: AgentConfig
    input_payload: object
    attachment_ids: list[UUID]
    config_transform: Callable[[AgentConfig], AgentConfig] | None = None
    private_inputs: PrivateInputs = field(default_factory=dict, repr=False)


async def _prepare(
    db: AsyncSession, run_id: UUID, *, leave_to_workers: bool = False
) -> _Dispatch | None:
    query = bound_deliveries().where(ConversationRun.id == run_id)
    row = (
        await db.execute(
            query.with_only_columns(
                Conversation.id,
                Conversation.user_id,
                Conversation.agent_id,
                ConversationRun.agent_id.label("accepted_agent_id"),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    if row.agent_id is None or row.agent_id != row.accepted_agent_id:
        raise InvalidDelivery
    context = await resolve_conversation_actor(db, row.id, row.user_id)
    await require_agent_run(context, row.agent_id)
    await chat_service.require_executable_conversation(db, row.id, context)
    conversation = await require_private_conversation(db, row.id, context)
    await refuse_run(db, tenant_id=context.tenant_id, agent_id=row.agent_id)
    await authorize_independent_job_execution(
        db, conversation_id=row.id, run_id=run_id, context=context
    )
    if leave_to_workers and await requires_task_worker(db, conversation.id, conversation.source):
        await enqueue_run(db, context, run_id=run_id)
        await db.commit()
        return None
    result = (
        await db.execute(
            query.add_columns(
                AgUiCommandReceipt.public_run_id,
                AgUiCommandReceipt.checkpoint_id,
                AgUiCommandReceipt.delivery_encrypted,
            )
        )
    ).one_or_none()
    if result is None:
        return None
    run, public_id, checkpoint_id, encrypted = result
    if not checkpoint_id or encrypted is None:
        raise InvalidDelivery
    identity = DeliveryIdentity(
        context.tenant_id,
        context.org_id,
        context.user_id,
        row.id,
        public_id,
        run_id,
        run.source,
        run.parent_run_id,
        checkpoint_id,
    )
    payload = await open_delivery(db, identity, encrypted)
    policy = admission_policy_for_run(run.metadata_json, context.tenant_id)
    if isinstance(payload, dict) and payload.pop("web_policy_version", None) != (
        policy.version if policy else None
    ):
        raise InvalidDelivery
    if policy is not None and (not isinstance(payload, dict) or policy.surface != "web_chat"):
        raise InvalidDelivery
    user = await db.get(User, context.user_id)
    if user is None or not user.is_active:
        raise InvalidDelivery
    current_user = queue_current_user(user)
    answers = payload.get("response") if isinstance(payload, dict) else None
    metadata = run.metadata_json or {}
    ends = (
        run.source == "resume"
        and isinstance(answers, dict)
        and (
            ends_run(answers, metadata.get("resume_decisions"))
            if "resumed_interrupt_ids" in metadata or "resume_decisions" in metadata
            else abandons_run(answers.values())
        )
    )
    if conversation.source not in DEDICATED_CHAT_SOURCES and not ends:
        await require_agent_ready(db, context, row.agent_id)
    restricted = bool((run.metadata_json or {}).get("goal_followup_input_id"))
    cancels = (
        run.source == "resume"
        and isinstance(answers, dict)
        and cancels_connection(answers, (run.metadata_json or {}).get("resume_decisions"))
    )
    left_out = await resume_left_out(db, run.id) if run.source == "resume" and not cancels else None
    from app.authz.connection_pins import pinned_profiles, run_profiles

    with (
        pinned_profiles(await run_profiles(db, run)),
        connections_strict(left_out),
        credentials_unrefreshed() if cancels else nullcontext(),
    ):
        cfg = await queue_worker.resolve_agent_context(
            db,
            row.id,
            current_user,
            context=context,
            checkpoint_id=checkpoint_id,
            contract_chat=run.execution_contract_version == 1,
            routed_model_id=await routed_model_id(db, run.id),
            include_subagents=not restricted,
            connection_mode="collect" if cancels else "raise",
            run_path=await origin_run_path(db, run) if run.source == "resume" else "chat",
        )
    if cfg.checkpoint_id != checkpoint_id:
        raise InvalidDelivery
    if run.source == "resume":
        from app.services.ag_ui_delivery_resume import (
            prepare_resume_delivery,
            resume_config_transform,
        )

        response = await prepare_resume_delivery(
            db,
            run=run,
            conversation=conversation,
            context=context,
            cfg=cfg,
            checkpoint_id=checkpoint_id,
            payload=payload,
        )
        private = payload.get("privateInputs", {}) if isinstance(payload, dict) else {}
        if not isinstance(private, dict) or (private and policy is None):
            raise InvalidDelivery
        return _Dispatch(
            run,
            current_user,
            cfg,
            response,
            [],
            resume_config_transform(cfg),
            read_delivery(private),
        )

    from app.services.ag_ui_fork import prepare_fork_delivery

    fork_input, attachments, previous_answer = await prepare_fork_delivery(
        db,
        run=run,
        conversation=conversation,
        context=context,
        user=current_user,
        cfg=cfg,
        checkpoint_id=checkpoint_id,
        payload=payload,
    )
    transform = None
    if run.source == "regenerate":
        history = fork_input["messages"].value
        remember_regeneration(run, payload, previous_answer, history)
        transform = partial(with_regeneration_guidance, target_msg=previous_answer, history=history)
        cfg = transform(cfg)
    return _Dispatch(run, current_user, cfg, fork_input, attachments, transform)


_TRANSIENT_CODE = "CREDENTIAL_TEMPORARILY_UNAVAILABLE"


async def _fail_before_start(
    scope: SessionTenant, run_id: UUID, *, failure: AppError | None = None
) -> ConversationRun | None:
    """Fail an accepted command that could not start. A connection failure (``failure``)
    keeps its code and what to connect for the card (1-5), outside protected
    conversations."""
    async with queue_company_session(scope) as db:
        run = await db.scalar(
            bound_deliveries()
            .where(ConversationRun.id == run_id)
            .with_for_update(of=ConversationRun)
            .options(*RUN_TERMINAL_OPTIONS)
        )
        if run is None:
            return None
        if failure is not None:
            metadata = await db.scalar(
                select(ConversationRun.metadata_json).where(ConversationRun.id == run_id)
            )
            if ADMISSION_METADATA_KEY in (metadata or {}):
                failure = None
        await transition_run(
            db,
            run,
            "failed",
            error_code="ag_ui_delivery_unavailable" if failure is None else failure.code,
            error_message="The accepted command could not be resumed.",
        )
        if failure is not None:
            needed = requirements.connection_error(failure)
            if needed is not None:
                await store_connection(db, run.id, requirements.requirements_of(needed))
        context = None
        if run.source == "resume" and run.org_id is not None and run.tenant_id is not None:
            context = OrgContext(org_id=run.org_id, tenant_id=run.tenant_id, user_id=run.user_id)
        await db.commit()
    if context is not None:
        from app.approvals.waiters import settle_best_effort

        await settle_best_effort(run_id, "failed", context)
    return run


async def _company(run_id: UUID) -> SessionTenant | None:
    return await queue_company_of(
        bound_deliveries()
        .with_only_columns(Conversation.tenant_id, Conversation.user_id)
        .where(ConversationRun.id == run_id)
    )


async def dispatch_ag_ui_run(
    run_id: UUID, *, registry: RunTaskRegistry | None = None
) -> ConversationRun | None:
    """Start an accepted run locally when no worker owns its delivery."""
    scope = await _company(run_id)
    if scope is None:
        return None
    async with queue_company_session(scope) as db:
        if await runs_held_by_workers(db, [run_id], queue_sessions()):
            return None
    return await _start_delivery(scope, run_id, registry, leave_to_workers=True)


async def dispatch_ag_ui_run_here(
    run_id: UUID, *, registry: RunTaskRegistry | None = None
) -> ConversationRun | None:
    """Start the run in this process. Its worker acquires the exclusive execution claim."""
    scope = await _company(run_id)
    if scope is None:
        return None
    return await _start_delivery(scope, run_id, registry)


@after_company_keys
async def _start_delivery(
    scope: SessionTenant,
    run_id: UUID,
    registry: RunTaskRegistry | None,
    *,
    leave_to_workers: bool = False,
) -> ConversationRun | None:
    registry = registry or queue_worker.get_run_task_registry()
    try:
        with fresh_run_decision_scope():
            async with queue_company_session(scope) as db:
                prepared = await _prepare(db, run_id, leave_to_workers=leave_to_workers)
                if prepared is None:
                    return None
                await db.commit()
            run = prepared.run
            try:
                with (
                    delivery_scope(prepared.private_inputs),
                    admitted_resume(
                        run.id, prepared.cfg, prepared.input_payload, parent=run.parent_run_id
                    )
                    if run.source == "resume" and run.execution_contract_version == 1
                    else nullcontext(),
                ):
                    await queue_worker.start_conversation_run(
                        run_id=run.id,
                        conversation_id=run.conversation_id,
                        cfg=prepared.cfg,
                        user=prepared.user,
                        input_payload=prepared.input_payload,
                        moldy_source=run.source,
                        registry=registry,
                        attachment_ids=prepared.attachment_ids,
                        config_transform=prepared.config_transform,
                        executor_fn=(
                            resume_agent_stream_langgraph
                            if run.source == "resume"
                            else execute_agent_stream_langgraph
                        ),
                    )
            except RunTaskAlreadyRegisteredError:
                if run_id not in registry.active_run_ids():
                    raise
            return run
    except (InvalidDelivery, ValueError):
        pass
    except (AppError, HTTPException) as error:
        status = error.status if isinstance(error, AppError) else error.status_code
        needed = requirements.connection_error(error)
        if needed is None and isinstance(error, AppError) and error.code == _TRANSIENT_CODE:
            needed = error
        if needed is not None:
            return await _fail_before_start(scope, run_id, failure=needed)
        if status >= 500:
            raise
    return await _fail_before_start(scope, run_id)


async def recover_ag_ui_deliveries(*, registry: RunTaskRegistry | None = None) -> int:
    registry = registry or queue_worker.get_run_task_registry()
    async with queue_sessions()() as db:
        run_ids = list(
            (await db.scalars(bound_deliveries().with_only_columns(ConversationRun.id))).all()
        )
    launched = 0
    for run_id in run_ids:
        if run_id in registry.active_run_ids():
            continue
        try:
            run = await dispatch_ag_ui_run(run_id, registry=registry)
        except Exception:
            logger.warning("Deferred AG-UI delivery will retry run_id=%s", run_id)
            continue
        if run is not None and run.status != "failed":
            launched += 1
    return launched
