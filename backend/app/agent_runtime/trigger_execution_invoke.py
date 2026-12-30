"""Trigger execution block 3: runtime config preparation, acceptance and invoke."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    resolved_llm_credential_id,
    resolved_llm_credential_scope,
)
from app.agent_runtime.fallback_credentials import bind_fallback_credentials
from app.agent_runtime.identity import AgentIdentityError
from app.agent_runtime.run_error_codes import denial_error_code, run_error_code
from app.agent_runtime.run_secrets import collect_cfg_secret_values
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.schedule_stop import stop_of
from app.agent_runtime.stream_error_messages import TRIGGER_RUN_FAILED
from app.agent_runtime.trigger_agent_config import (
    TriggerConfigSource,
    build_trigger_agent_config,
)
from app.agent_runtime.trigger_calendar import run_clock
from app.agent_runtime.trigger_execution_materialization import (
    TriggerMaterialized,
    TriggerOutcome,
)
from app.approvals.emergency import STOPPED_CODE
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.database import tenant_session
from app.exceptions import AppError
from app.guardrails.history import watch_refused_input
from app.guardrails.policy import resolve as resolve_guardrails
from app.guardrails.policy import resolve_tool_risk
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.services import trigger_service

logger = logging.getLogger("app.agent_runtime.trigger_executor")


def _executor_attr(name: str) -> Any:
    """Return ``trigger_executor.<name>`` as currently bound (tests patch it)."""

    from app.agent_runtime import trigger_executor

    return getattr(trigger_executor, name)


async def _configure_legacy_children(db: AsyncSession, agent: Agent, cfg: AgentConfig) -> None:
    await _executor_attr("_configure_trigger_subagents")(
        _executor_attr("_TriggerSubagentBuild")(agent, db, cfg)
    )
    cfg.secret_values.update(collect_cfg_secret_values(cfg))


@dataclass(frozen=True, slots=True)
class TriggerInvoked:
    output: Any
    refused_run_id: uuid.UUID | None = None


async def invoke_trigger_run(
    db: AsyncSession, trigger_id: str, materialized: TriggerMaterialized
) -> TriggerInvoked | TriggerOutcome:
    trigger, run, agent = materialized.trigger, materialized.run, materialized.agent
    context, identity = materialized.context, materialized.identity
    effective_prompt, agent_skills = materialized.effective_prompt, materialized.agent_skills
    tools_config, conversation = materialized.tools_config, materialized.conversation
    runtime_policy = materialized.runtime_policy

    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
    logger.info(
        "Trigger %s executing in conversation %s at %s",
        trigger_id,
        conversation.id,
        now_str,
    )

    from app.llm_gateway.registry import apply_bindings, resolve_chat_key

    api_key, registered = await resolve_chat_key(
        db,
        agent,
        AgentCredentialAccess(context, identity),
        _executor_attr("resolve_llm_api_key_for_agent"),
    )
    llm_credential_scope = resolved_llm_credential_scope()
    used_credential_id = resolved_llm_credential_id()
    fallback_chain = await _executor_attr("_resolve_fallback_chain")(db, agent.model_fallback_list)
    fallback_chain = await bind_fallback_credentials(
        db,
        fallback_chain,
        agent,
        AgentCredentialAccess(context, identity),
        record_credential_ids=True,
    )
    cfg = build_trigger_agent_config(
        TriggerConfigSource(
            agent=agent,
            context=context,
            identity=identity,
            effective_prompt=effective_prompt,
            agent_skills=agent_skills,
            tools_config=tools_config,
            thread_id=str(conversation.id),
            runtime_policy=runtime_policy,
            api_key=api_key,
            llm_credential_scope=llm_credential_scope,
            resolved_model_credential_id=used_credential_id,
            fallback_chain=fallback_chain,
            access_plan=materialized.access_plan,
            approval_policy=trigger.approval_policy,
            schedule_stop=stop_of(run),
        )
    )
    apply_bindings(cfg, registered)
    cfg.guardrail_rules = await resolve_guardrails(
        db, context.tenant_id, agent.id, agent.runtime_profile
    )
    cfg.guardrail_resolved = True
    cfg.tool_risk = await resolve_tool_risk(db, context.tenant_id, agent.runtime_profile)
    await db.flush()
    prepared = settings.prepared_run_lease_enabled and not materialized.needs_approval
    if not prepared:
        try:
            await _configure_legacy_children(db, agent, cfg)
        except AgentIdentityError as exc:
            logger.warning("Trigger %s blocked by subagent identity policy: %s", trigger_id, exc)
            await trigger_service.finish_trigger_run(
                db,
                trigger=trigger,
                run=run,
                conversation=conversation,
                status="failed",
                error_message=str(exc),
                thread_id=str(conversation.id),
            )
            await db.refresh(run)
            return TriggerOutcome(run)
    run.conversation_id = conversation.id
    await db.flush()
    try:
        accepted = await trigger_service.accept_owned_execution(
            db,
            trigger_service.OwnedExecutionRequest(
                conversation_id=conversation.id,
                root_agent_id=agent.id,
                context=context,
                source="trigger",
                run_metadata=run_clock(run.id) or None,
                input_preview=run.input_message,
                envelope=trigger_service.ExecutionEnvelopeRef("trigger", run.id),
            ),
        )
    except AppError as exc:
        if exc.code == STOPPED_CODE:
            await trigger_service.finish_trigger_run(
                db,
                trigger=trigger,
                run=run,
                conversation=conversation,
                status="skipped",
                error_message=exc.message,
                reason_code=STOPPED_CODE,
            )
            await db.refresh(run)
            return TriggerOutcome(run)
        if exc.code != "quota_exceeded":
            raise
        await trigger_service.finish_blocked_trigger_run(
            db,
            trigger=trigger,
            run=run,
            reason="quota_exceeded",
            error=exc,
            conversation=conversation,
        )
        await db.refresh(run)
        return TriggerOutcome(run)
    await db.commit()

    async def invoke() -> Any:
        return await _executor_attr("_invoke_trigger")(
            _executor_attr("_TriggerInvocation")(
                cfg, run.input_message, accepted.run_id, trigger.id, run.id
            )
        )

    ownership = trigger_service.RuntimeOwnershipRequest(
        run_id=accepted.run_id,
        conversation_id=conversation.id,
        root_agent_id=agent.id,
        context=context,
        connection_skipped=tuple(cfg.connection_skipped),
    )

    async def legacy_fallback() -> Any:
        async with tenant_session(context, maker=_executor_attr("async_session")) as child_db:
            await _configure_legacy_children(child_db, agent, cfg)
            started = await child_db.get(ConversationRun, accepted.run_id)
            if started is not None and cfg.connection_skipped:
                requirements.record_skipped(started, cfg.connection_skipped)
                await child_db.commit()
        return await invoke()

    try:
        with watch_refused_input() as refused:
            if prepared:
                target = trigger_service.PreparedTriggerTarget(
                    trigger.id, run.id, run.source == "run_now", ownership
                )
                output = await trigger_service.run_prepared_trigger_execution(
                    target, legacy_fallback
                )
            else:
                output = await trigger_service.run_owned_execution(ownership, invoke)
    except trigger_service.PreparedTriggerTerminalError as exc:
        logger.info("Trigger %s %s before activation", trigger_id, exc.status)
        await trigger_service.finish_trigger_run(
            db,
            trigger=trigger,
            run=run,
            conversation=conversation,
            status=exc.status,
            error_message=exc.message,
        )
        await db.refresh(run)
        return TriggerOutcome(run)
    except AppError as exc:
        if prepared and isinstance(exc, AgentIdentityError):
            logger.warning("Trigger %s blocked by subagent identity policy: %s", trigger_id, exc)
            await trigger_service.finish_trigger_run(
                db,
                trigger=trigger,
                run=run,
                conversation=conversation,
                status="failed",
                error_message=str(exc),
                thread_id=str(conversation.id),
            )
        elif (reason := trigger_service.dispatch_reason(exc)) is not None:
            await trigger_service.finish_blocked_trigger_run(
                db, trigger=trigger, run=run, reason=reason, error=exc, conversation=conversation
            )
        else:
            logger.info("Trigger %s stopped before invoke: %s", trigger_id, exc.code)
        await db.refresh(run)
        return TriggerOutcome(run)
    except Exception as exc:
        logger.exception("Trigger %s: agent execution failed", trigger_id)
        message = denial_error_code(exc) or (
            exc.code
            if isinstance(exc, trigger_service.PreparedTriggerFailedError)
            else run_error_code(exc, TRIGGER_RUN_FAILED)
        )
        reason = trigger_service.dispatch_failure_reason(exc)
        if reason is not None:
            await trigger_service.finish_blocked_trigger_run(
                db,
                trigger=trigger,
                run=run,
                reason=reason,
                message=message,
                conversation=conversation,
                thread_id=str(conversation.id),
            )
        else:
            await trigger_service.finish_trigger_run(
                db,
                trigger=trigger,
                run=run,
                conversation=conversation,
                status="failed",
                error_message=message,
                thread_id=str(conversation.id),
            )
        await db.refresh(run)
        return TriggerOutcome(run)
    refused_run = accepted.run_id if refused or refused.steer_message_ids else None
    return TriggerInvoked(output, refused_run_id=refused_run)
