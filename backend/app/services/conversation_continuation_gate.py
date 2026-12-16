"""Keep an unchecked branch or approval answer out of a protected chat turn."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.memory_paths import origin_run_path
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
from app.conversation_runs.sources import web_input_path
from app.guardrails.pinning import ADMISSION_METADATA_KEY, admission_policy_for_run
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun


async def fork_policy(
    db: AsyncSession, conversation: Conversation, context: OrgContext, profile: str
) -> GatePolicy | None:
    if web_input_path(conversation.source, profile) != "web_ingress":
        return None
    current = await current_web_ingress_policy(db, context.tenant_id)
    if current.mode == "off":
        return None
    from app.config import settings
    from app.conversation_gate.admission_versions import recheck_policy_dependencies
    from app.conversation_runs.site import require_gate_capable_workers
    from app.services.conversation_run_queue_worker import _session_factory

    if current.surface != "web_chat" or not settings.conversation_gate_web_enabled:
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    # In-memory SQLite shares one connection. Closing a second session would roll back
    # the caller's uncommitted runtime snapshot and receipt.
    if db.get_bind().dialect.name == "sqlite":
        from contextlib import nullcontext

        await require_gate_capable_workers(lambda: nullcontext(db))
    else:
        await require_gate_capable_workers(_session_factory())
    await recheck_policy_dependencies(db, current)
    return current


async def _require_unprotected_web_policy(
    db: AsyncSession, conversation: Conversation, context: OrgContext, profile: str
) -> bool:
    if web_input_path(conversation.source, profile) != "web_ingress":
        return False
    current = await current_web_ingress_policy(db, context.tenant_id)
    if current.mode != "off":
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return True


async def require_unprotected_resume(
    db: AsyncSession, conversation: Conversation, context: OrgContext, parent: ConversationRun
) -> bool:
    """The caller has authorized this exact parent. An inbox resume keeps its origin."""
    path = await origin_run_path(db, parent)
    if conversation.source not in {"ui", "draft"}:
        return False
    admitted = admission_policy_for_run(parent.metadata_json, context.tenant_id)
    if admitted is not None and admitted.mode != "off":
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if path != "chat":
        return False
    profile = await db.scalar(
        select(Agent.runtime_profile).where(Agent.id == conversation.agent_id)
    )
    if profile is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return await _require_unprotected_web_policy(db, conversation, context, profile)


async def protected_fork_producers(
    db: AsyncSession, conversation: Conversation, context: OrgContext, profile: str
) -> frozenset[str]:
    if conversation.source not in {"ui", "draft"}:
        return frozenset()
    await _require_unprotected_web_policy(db, conversation, context, profile)
    producers = await db.scalars(
        select(ConversationRun.id).where(
            ConversationRun.conversation_id == conversation.id,
            private_run_predicate(context),
            ConversationRun.metadata_json[ADMISSION_METADATA_KEY].as_string().is_not(None),
        )
    )
    return frozenset(str(run_id) for run_id in producers)
