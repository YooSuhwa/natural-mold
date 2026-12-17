"""Transactional conversation runtime-policy snapshot ownership."""

from __future__ import annotations

import uuid

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import (
    ASSISTANT_RUNTIME_POLICY,
    LEGACY_RUNTIME_POLICY,
    SKILL_BUILDER_RUNTIME_POLICY,
    ResolvedRuntimePolicy,
    runtime_policy_to_json,
    validate_runtime_policy_snapshot,
)
from app.authz.execution_lock_cursor import LockClass
from app.authz.organization_execution_gateway import (
    acquire_execution_proof,
    extend_proof_conversation,
    held_conversation,
)
from app.authz.organization_execution_locks import execution_conversation_predicate
from app.authz.organization_execution_proof import (
    ExecutionTransactionProof,
    execution_scope,
    live_proof,
)
from app.authz.private_actor import require_private_actor
from app.authz.run_agent_loader import require_shared_run_agent, run_agent_scope_predicate
from app.error_codes import agent_not_found, conversation_not_found
from app.exceptions import AppError
from app.models.agent import (
    AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT,
    AGENT_RUNTIME_PROFILE_SKILL_BUILDER,
    AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT,
    Agent,
)
from app.models.agent_api import AgentApiRun
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services.company_execution_settings import (
    company_resolved_policy,
    company_runtime_settings,
)


def snapshot_from_conversation(conversation: Conversation) -> ResolvedRuntimePolicy | None:
    """Parse the all-or-none policy tuple stored on a conversation."""
    return validate_runtime_policy_snapshot(
        conversation.runtime_policy_snapshot,
        conversation.runtime_policy_version,
        conversation.runtime_policy_hash,
        conversation.runtime_policy_source,
    )


def _persist_snapshot(
    conversation: Conversation,
    resolved: ResolvedRuntimePolicy,
) -> None:
    conversation.runtime_policy_snapshot = runtime_policy_to_json(resolved.effective)
    conversation.runtime_policy_version = resolved.effective.version
    conversation.runtime_policy_hash = resolved.policy_hash
    conversation.runtime_policy_source = resolved.source


async def _has_prior_execution(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    current_trigger_run_id: uuid.UUID | None,
) -> bool:
    for model in (ConversationRun, AgentApiRun, AgentTriggerRun):
        statement = select(model.id).where(model.conversation_id == conversation_id)
        if model is AgentTriggerRun and current_trigger_run_id is not None:
            statement = statement.where(model.id != current_trigger_run_id)
        prior_id = await db.scalar(statement.limit(1))
        if prior_id is not None:
            return True
    return False


async def ensure_conversation_runtime_policy_from_locked_proof(
    db: AsyncSession,
    proof: ExecutionTransactionProof,
    target: ConversationPolicyTarget,
) -> tuple[Conversation, Agent, ResolvedRuntimePolicy]:
    """Initialize one scoped snapshot using rows the execution proof already locked.

    The Conversation is the proof's locked row and the Agent is serialized by the
    proof's Agent lifecycle lock, so no earlier lock class is reacquired.
    """
    proof.require_live(db)
    proof.require_scope(execution_scope(target.context))
    conversation = held_conversation(db, target.conversation_id, context=target.context)
    if conversation is None:
        raise conversation_not_found()
    if conversation.agent_id not in proof.agent_ids:
        raise agent_not_found()
    result = await db.execute(
        select(Agent, Agent.runtime_profile, Agent.runtime_policy).where(
            Agent.id == conversation.agent_id, run_agent_scope_predicate(target.context)
        )
    )
    row = result.one_or_none()
    if row is None:
        raise agent_not_found()
    agent, runtime_profile, agent_policy = row
    await require_shared_run_agent(agent, target.context)
    existing = snapshot_from_conversation(conversation)
    if existing is not None:
        return conversation, agent, existing

    prior_execution = await _has_prior_execution(db, conversation.id, target.current_trigger_run_id)
    if runtime_profile == AGENT_RUNTIME_PROFILE_SKILL_BUILDER:
        resolved = SKILL_BUILDER_RUNTIME_POLICY
    elif runtime_profile in {
        AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT,
        AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT,
    }:
        resolved = ASSISTANT_RUNTIME_POLICY
    elif prior_execution:
        resolved = LEGACY_RUNTIME_POLICY
    else:
        try:
            tenant = proof.cursor.held_row(LockClass.TENANT, target.context.tenant_id)
            if not isinstance(tenant, Tenant):
                raise conversation_not_found()
            resolved = company_resolved_policy(agent_policy, company_runtime_settings(tenant))
            from app.approvals.overrides import snapshot

            resolved = await snapshot(db, target.context, agent.id, resolved)
        except PydanticValidationError:
            from app.agent_runtime.runtime_policy import RuntimePolicySnapshotError

            raise RuntimePolicySnapshotError from None
    _persist_snapshot(conversation, resolved)
    return conversation, agent, resolved


async def ensure_conversation_runtime_policy(
    db: AsyncSession, target: ConversationPolicyTarget
) -> tuple[Conversation, Agent, ResolvedRuntimePolicy]:
    """Compatibility gateway: reuse this transaction's proof or acquire the canonical prefix."""
    proof = live_proof(db)
    try:
        await require_private_actor(db, target.context)
        if proof is not None and not proof.covers_conversation(target.conversation_id):
            await extend_proof_conversation(db, proof, target.context, target.conversation_id)
        if proof is None:
            agent_id = await db.scalar(
                select(Conversation.agent_id)
                .where(
                    Conversation.id == target.conversation_id,
                    execution_conversation_predicate(target.context),
                )
                .execution_options(autoflush=False)
            )
            if agent_id is None:
                raise conversation_not_found()
            proof = await acquire_execution_proof(
                db,
                target.context,
                root_agent_id=agent_id,
                conversation_ids=(target.conversation_id,),
            )
    except AppError as exc:
        if exc.code in {"AGENT_ARCHIVED", "AGENT_NOT_FOUND"}:
            raise
        raise conversation_not_found() from None
    return await ensure_conversation_runtime_policy_from_locked_proof(db, proof, target)


def copy_snapshot_to_run(
    run: ConversationRun,
    resolved: ResolvedRuntimePolicy,
) -> None:
    """Copy immutable conversation provenance to a new durable run."""
    run.runtime_policy_version = resolved.effective.version
    run.runtime_policy_hash = resolved.policy_hash
    run.runtime_policy_source = resolved.source


def require_parent_snapshot_match(
    parent: ConversationRun,
    resolved: ResolvedRuntimePolicy,
) -> None:
    """Reject resume when parent provenance does not exactly match its conversation."""
    parent_tuple = (
        parent.runtime_policy_version,
        parent.runtime_policy_hash,
        parent.runtime_policy_source,
    )
    expected = (resolved.effective.version, resolved.policy_hash, resolved.source)
    if parent_tuple == (None, None, None) and resolved.source in {
        "legacy_compat",
        "server_owned",
    }:
        parent.runtime_policy_version, parent.runtime_policy_hash, parent.runtime_policy_source = (
            expected
        )
        return
    if parent_tuple != expected:
        from app.agent_runtime.runtime_policy import RuntimePolicySnapshotError

        raise RuntimePolicySnapshotError
