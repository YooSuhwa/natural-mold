"""Scheduler entrypoint — executes a single trigger run.

Greenfield M5: pulls everything via ``chat_service.get_agent_with_tools`` so
prefetch matches the conversations router exactly. The legacy
``llm_provider`` join + Fernet decrypt is replaced by the same user-owned
credential resolver used by conversations. Env/system credentials stay
reserved for internal service flows.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.agent_stream_runner import execute_agent_invoke
from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
from app.agent_runtime.identity import (
    AgentIdentityError,
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.run_secrets import collect_cfg_secret_values
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_policy import RuntimePolicySnapshotError
from app.agent_runtime.subagents import build_subagents_config
from app.agent_runtime.trigger_execution_claim import claim_trigger_run
from app.agent_runtime.trigger_execution_delivery import (
    deliver_trigger_success,
    deliver_trigger_waiting,
)
from app.agent_runtime.trigger_execution_invoke import invoke_trigger_run
from app.agent_runtime.trigger_execution_materialization import (
    TriggerOutcome,
    materialize_trigger_run,
)
from app.approvals.recording import pause, waiting_interrupts
from app.approvals.service import RunOrigin
from app.approvals.triggers import TriggerAwaitingApproval
from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.org_context import OrgContext
from app.authz.trigger_scope import require_trigger_actor
from app.database import async_session, platform_session, tenant_session
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.model import Model
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services import chat_service, trigger_service
from app.tools.risk import format_trigger_block_reason

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _TriggerSubagentBuild:
    agent: Agent
    db: AsyncSession
    config: AgentConfig


@dataclass(frozen=True, slots=True)
class _TriggerInvocation:
    config: AgentConfig
    input_message: str
    run_id: uuid.UUID
    trigger_id: uuid.UUID | None = None
    trigger_run_id: uuid.UUID | None = None


async def _configure_trigger_subagents(request: _TriggerSubagentBuild) -> None:
    subagents, display_names = await build_subagents_config(
        request.agent,
        db=request.db,
        parent_cfg=request.config,
        is_trigger_mode=True,
    )
    request.config.subagents_config = subagents
    request.config.subagent_display_names = display_names


async def _invoke_trigger(request: _TriggerInvocation) -> str | TriggerAwaitingApproval:
    from app.agent_runtime.message_utils import RuntimeMessage
    from app.conversation_runs.sources import schedule_input_id

    message: RuntimeMessage = {"role": "user", "content": request.input_message}
    if request.trigger_run_id:
        message["id"] = schedule_input_id(request.trigger_run_id)
    output = await execute_agent_invoke(
        request.config,
        [message],
        run_id=str(request.run_id),
        moldy_source="trigger",
    )
    if request.config.unattended_approval != "wait" or request.trigger_run_id is None:
        return output
    waiting = await waiting_interrupts(uuid.UUID(request.config.thread_id))
    if (
        waiting
        and request.trigger_id is not None
        and await pause(
            run_id=request.run_id,
            context=request.config.org_context,
            interrupts=waiting,
            origin=RunOrigin(
                source="trigger",
                trigger_id=request.trigger_id,
                trigger_run_id=request.trigger_run_id,
            ),
            secret_values=request.config.secret_values,
        )
    ):
        return TriggerAwaitingApproval(waiting[-1].interrupt_id, output)
    return output


async def _resolve_fallback_chain(db, fallback_list):
    """Resolve ``Agent.model_fallback_list`` (UUID strings) into chain dicts.

    Mirrors the conversations router helper so trigger runs and chat use the
    same resolution rules: missing rows are silently dropped.
    """

    if not fallback_list:
        return None
    fallback_uuids: list[uuid.UUID] = []
    for raw in fallback_list:
        try:
            fallback_uuids.append(uuid.UUID(str(raw)))
        except (TypeError, ValueError):
            continue
    if not fallback_uuids:
        return None
    result = await db.execute(select(Model).where(Model.id.in_(fallback_uuids)))
    rows = {row.id: row for row in result.scalars().all()}
    chain = []
    for fid in fallback_uuids:
        row = rows.get(fid)
        if row is None:
            continue
        chain.append(
            {
                "provider": row.provider,
                "model_name": row.model_name,
                "base_url": row.base_url,
                "model_id": str(row.id),
            }
        )
    return chain or None


async def _trigger_tenant(trigger_uuid: uuid.UUID) -> OrgContext | None:
    """Open the worker session in the persisted owner's company and organization."""
    async with platform_session("scheduler.trigger_dispatch", maker=async_session) as db:
        row = (
            await db.execute(
                select(AgentTrigger.org_id, AgentTrigger.tenant_id, AgentTrigger.user_id).where(
                    AgentTrigger.id == trigger_uuid
                )
            )
        ).one_or_none()
    return None if row is None else OrgContext(row.org_id, row.tenant_id, row.user_id)


async def execute_trigger(
    trigger_id: str, *, force: bool = False, firing_id: uuid.UUID | None = None
) -> AgentTriggerRun | None:
    """Called by APScheduler when a trigger fires."""

    trigger_uuid = uuid.UUID(trigger_id)
    tenant = await _trigger_tenant(trigger_uuid)

    async with tenant_session(tenant, maker=async_session) as db:
        claim = await claim_trigger_run(
            db, trigger_id, trigger_uuid, force=force, firing_id=firing_id
        )
        if claim is None or isinstance(claim, AgentTriggerRun):
            return claim
        from app.agent_runtime.basic_tools import basic_tools_scope
        from app.agent_runtime.trigger_calendar import run_clock

        with basic_tools_scope(run_clock(claim.run.id)):
            materialized = await materialize_trigger_run(db, trigger_id, claim, force=force)
            if isinstance(materialized, TriggerOutcome):
                return materialized.run
            invoked = await invoke_trigger_run(db, trigger_id, materialized)
        if isinstance(invoked, TriggerOutcome):
            return invoked.run
        if isinstance(invoked.output, TriggerAwaitingApproval):
            return await deliver_trigger_waiting(db, trigger_id, materialized)
        return await deliver_trigger_success(
            db, trigger_id, materialized, invoked.output, refused_run_id=invoked.refused_run_id
        )


__all__ = ["AgentCredentialAccess", "resolve_llm_api_key_for_agent", "AgentIdentityError"]
__all__ += ["AgentRunSource", "make_agent_runtime_name", "resolve_agent_run_identity"]
__all__ += ["collect_cfg_secret_values", "RuntimePolicySnapshotError", "AgentExecutionTarget"]
__all__ += ["load_agent_tree_for_execution", "require_trigger_actor", "AppError", "AgentTrigger"]
__all__ += ["ConversationPolicyTarget", "chat_service", "trigger_service"]
__all__ += ["format_trigger_block_reason"]
