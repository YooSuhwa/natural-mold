"""Read the effective web send policy before reserving its execution transaction."""

from __future__ import annotations

from dataclasses import dataclass, replace
from uuid import UUID

from ag_ui.core import RunAgentInput
from ag_ui.core import UserMessage as WireUserMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_execution_scope import assert_agent_tree_executable
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_scope import require_private_conversation
from app.authz.error_codes import agent_archived
from app.authz.org_context import OrgContext
from app.authz.run_agent_loader import authorize_shared_tree
from app.authz.run_decisions import fresh_run_decision_scope
from app.config import settings
from app.conversation_gate.admission_versions import locked_web_publication
from app.conversation_gate.decisions import GateReason, GateRejected, record_decision
from app.conversation_gate.ingress import Admitted, admit
from app.conversation_gate.policy import GatePolicy, GateScope, current_web_ingress_policy
from app.conversation_runs import site
from app.conversation_runs.inbox import UserMessage, inbox_gate_value
from app.conversation_runs.sources import web_input_path
from app.error_codes import conversation_not_found
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.services.ag_ui_commands import has_command_receipt
from app.services.ag_ui_retry import (
    CheckedRetrySource,
    historical_retry_policy,
    read_protected_retry,
)
from app.services.ag_ui_start_effects import authorize_start_attachments
from app.services.ag_ui_start_input import (
    parse_start_input,
    retry_request_id,
    start_message_id,
    web_request_id,
)
from app.services.agent_lifecycle_locks import read_agent_tree
from app.services.conversation_run_queue_worker import _session_factory as queue_sessions


@dataclass(frozen=True, slots=True)
class WebIntake:
    agent_id: UUID
    scope: GateScope
    policy: GatePolicy
    historical_policy: GatePolicy | None

    @property
    def inspection_policy(self) -> GatePolicy:
        return self.historical_policy or self.policy


@dataclass(frozen=True, slots=True)
class CheckedPost:
    post: UserMessage
    proof: Admitted
    retry_source: CheckedRetrySource | None = None
    prohibit_original: bool = False


async def prepare_web_intake(
    db: AsyncSession, context: OrgContext, conversation: Conversation, run_input: RunAgentInput
) -> tuple[WebIntake | None, bool]:
    """Return a policy for a new standard send/retry, or an authorized-replay hint."""
    controls = run_input.forwarded_props
    moldy = controls.get("moldy") if isinstance(controls, dict) else None
    operation = moldy.get("operation", "send") if isinstance(moldy, dict) else "send"
    if (
        conversation.source not in ("ui", "draft")
        or run_input.resume
        or operation not in ("send", "retry")
    ):
        return None, False
    conversation = await require_private_conversation(db, conversation.id, context)
    agent_id = conversation.agent_id
    if agent_id is None or conversation.agent_lifecycle_state == "purged":
        raise agent_archived()
    profile = await db.scalar(select(Agent.runtime_profile).where(Agent.id == agent_id))
    if profile is None or web_input_path(conversation.source, profile) != "web_ingress":
        return None, False
    if await has_command_receipt(db, context, conversation.id, run_input.run_id):
        return None, True
    scope = GateScope.from_context(context, conversation.id, "inbox", "chat", path="web_ingress")
    policy = await current_web_ingress_policy(db, context.tenant_id)
    historical = None
    if policy.mode == "off" and operation == "retry":
        parsed = parse_start_input(run_input, conversation.id)
        if parsed.retry_input_id is not None:
            historical = await historical_retry_policy(
                db, context, conversation.id, parsed.retry_input_id
            )
    return WebIntake(agent_id, scope, policy, historical), False


async def check_new_web_post(
    db: AsyncSession, intake: WebIntake, context: OrgContext, run_input: RunAgentInput
) -> CheckedPost | None:
    policy = intake.inspection_policy
    if policy.mode == "off":
        return None
    with fresh_run_decision_scope():
        tree = await read_agent_tree(db, intake.agent_id)
        assert_agent_tree_executable(
            tree, context, shared=await authorize_shared_tree(tree, context)
        )
        await require_agent_run(context, intake.agent_id)
    parsed = parse_start_input(run_input, intake.scope.conversation_id, protected=True)
    if not settings.conversation_gate_web_enabled:
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    if parsed.attachment_ids:
        await authorize_start_attachments(
            db, context, intake.scope.conversation_id, parsed.attachment_ids, lock=False
        )
    retry_source = None
    prohibit_original = policy.prohibit_original
    input_payload = parsed.input_payload
    attachments = parsed.attachment_ids
    request_id = web_request_id(run_input.run_id)
    if parsed.retry_input_id is not None:
        input_payload, retry_source, previous, attachments = await read_protected_retry(
            db,
            context,
            intake.scope.conversation_id,
            intake.agent_id,
            parsed.retry_input_id,
            run_input.run_id,
        )
        if intake.historical_policy is not None and policy.version != previous.version:
            raise GateRejected(GateReason.STALE_POLICY)
        prohibit_original = prohibit_original or previous.prohibit_original
        public_message_id = str(parsed.retry_input_id)
        request_id = retry_request_id(parsed.retry_input_id)
    else:
        last = run_input.messages[-1] if run_input.messages else None
        if (
            parsed.operation != "send"
            or not isinstance(last, WireUserMessage)
            or len(last.id) > 200
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        public_message_id = last.id
        if "resource_context" in input_payload:
            from app.services.chat_resource_context_integration import (
                freeze_resource_context_payload,
            )
            from app.services.chat_resource_context_sources import ResourceContextScope

            input_payload = await freeze_resource_context_payload(
                db,
                ResourceContextScope(context, intake.agent_id, intake.scope.conversation_id),
                input_payload,
            )
    post = UserMessage(
        conversation_id=intake.scope.conversation_id,
        context=context,
        client_request_id=request_id,
        input_payload=input_payload,
        attachment_ids=attachments,
        priority=100 if parsed.strategy == "interrupt" else 0,
        input_id=UUID(
            start_message_id(
                intake.scope.conversation_id, run_input.run_id, public_message_id, protected=True
            )
        ),
    )
    await db.rollback()
    await site.require_gate_capable_workers(queue_sessions())
    scope, value = inbox_gate_value(post)
    protected, proof = await admit(
        policy,
        scope,
        value,
        public_ids=(run_input.run_id, public_message_id),
        retry_input_id=parsed.retry_input_id,
    )
    payload = protected["input_payload"]
    if not isinstance(payload, dict):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return CheckedPost(replace(post, input_payload=payload), proof, retry_source, prohibit_original)


def recheck_web_intake(
    db: AsyncSession,
    intake: WebIntake,
    conversation: Conversation,
    runtime_profile: str,
    *,
    inspected: bool,
) -> None:
    """The execution proof holds the tenant, agent and conversation until commit."""
    if (
        intake.agent_id != conversation.agent_id
        or web_input_path(conversation.source, runtime_profile) != intake.scope.path
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    if inspected and not settings.conversation_gate_web_enabled:
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    published, tenant_version = locked_web_publication(db, intake.scope.tenant_id)
    if (intake.policy.mode != "off") != published or tenant_version != intake.policy.tenant_etag:
        raise GateRejected(GateReason.STALE_POLICY)


async def record_web_refusal(
    db: AsyncSession, intake: WebIntake, context: OrgContext, reason: GateReason
) -> None:
    """Keep the body-free decision separate from every rolled back admission effect."""
    current = await require_private_conversation(db, intake.scope.conversation_id, context)
    if current.agent_id != intake.agent_id:
        raise conversation_not_found()
    await record_decision(
        db, intake.scope, policy_version=intake.inspection_policy.version, reason=reason
    )
    await db.commit()
