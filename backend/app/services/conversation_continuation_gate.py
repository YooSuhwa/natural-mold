"""Keep an unchecked branch or approval answer out of a protected chat turn."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.memory_paths import origin_run_path
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import current_web_ingress_policy
from app.conversation_runs.sources import web_input_path
from app.guardrails.pinning import ADMISSION_METADATA_KEY, admission_policy_for_run
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun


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
    # A company can turn its policy off after a protected turn finished. The root
    # checkpoint ancestry, including any regenerated answer, identifies the affected fork.
    producers = await db.scalars(
        select(ConversationRun.id).where(
            ConversationRun.conversation_id == conversation.id,
            private_run_predicate(context),
            ConversationRun.metadata_json[ADMISSION_METADATA_KEY].as_string().is_not(None),
        )
    )
    return frozenset(str(run_id) for run_id in producers)
