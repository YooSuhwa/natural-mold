"""Count observations at admission and on an assembled root answer, never on wire fragments."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid5

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ExtendedModelResponse, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage
from pydantic_core import to_json
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.chat_recovery.fence import current_run_fence
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.ingress import Admitted, inspect_with_observations, validate_proof
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
from app.database import tenant_session
from app.guardrails.events import RunScope, parse_uuid
from app.models.audit_event import AuditEvent
from app.services import audit_service
from app.services.conversation_gate_feedback import INPUT, OUTPUT

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig

logger = logging.getLogger(__name__)


def observing(policy: GatePolicy) -> bool:
    return policy.mode == "observe" or (
        policy.mode == "enforce" and any(action == "observe" for _, action in policy.entity_actions)
    )


async def record_input(
    db: AsyncSession, admitted: Admitted, *, target_type: str = "conversation"
) -> None:
    if not admitted.policy or not observing(admitted.policy):
        return
    validate_proof(admitted)
    scope = admitted.scope
    await audit_service.record_event(
        db,
        action=INPUT,
        actor_type="system",
        owner_user_id=scope.user_id,
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        target_type=target_type,
        target_id=scope.conversation_id,
        outcome="success",
        metadata={
            "policy_version": admitted.policy_version,
            "decision": admitted.outcome,
            "observed_counts": dict(admitted.observed_counts),
        },
    )


async def record_answer(
    db: AsyncSession,
    policy: GatePolicy,
    context: OrgContext,
    conversation_id: UUID,
    run_id: UUID,
    message: AIMessage,
    *,
    structured: object | None = None,
) -> None:
    if (
        not observing(policy)
        or (message.tool_calls and structured is None)
        or policy.tenant_id != context.tenant_id
    ):
        return
    event_id = uuid5(run_id, f"gate-output/{message.id or 'final'}")
    if await db.get(AuditEvent, event_id) is not None:
        return
    text = str(message.text) if structured is None else to_json(structured).decode()
    _, counts = await inspect_with_observations(policy, text, direction="egress")
    event = await audit_service.record_event(
        db,
        action=OUTPUT,
        actor_type="system",
        owner_user_id=context.user_id,
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        target_type="conversation",
        target_id=conversation_id,
        run_id=run_id,
        outcome="success",
        metadata={
            "policy_version": policy.version,
            "decision": "allowed",
            "observed_counts": dict(counts),
        },
    )
    event.id = event_id


def unattended_output(cfg: AgentConfig, run_id: str | None) -> tuple[OutputObservation, ...]:
    from app.approvals.tool_modes import UNATTENDED_PATHS

    if cfg.run_path not in UNATTENDED_PATHS or cfg.runtime_profile != "standard":
        return ()
    scope = RunScope(
        cfg.org_context,
        parse_uuid(cfg.thread_id),
        parse_uuid(cfg.agent_id),
        cfg.conversation_run_id or run_id,
    )
    return (OutputObservation(None, scope),)


class OutputObservation(AgentMiddleware):
    def __init__(self, policy: GatePolicy | None, scope: RunScope | None) -> None:
        self.policy = policy
        self.scope = scope

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        response = await handler(request)
        result = (
            response.model_response if isinstance(response, ExtendedModelResponse) else response
        )
        if not isinstance(result, ModelResponse):
            return response
        fence = current_run_fence()
        if fence:
            context, conversation_id, run_id = fence.tenant, fence.conversation_id, fence.run_id
        elif self.scope and isinstance(self.scope.org_context, OrgContext):
            context = self.scope.org_context
            conversation_id = self.scope.conversation_id
            run_id = parse_uuid(self.scope.run_id)
        else:
            return response
        if conversation_id is None or run_id is None:
            return response
        for message in result.result:
            if not isinstance(message, AIMessage) or (
                message.tool_calls and result.structured_response is None
            ):
                continue
            try:
                async with tenant_session(context) as db:
                    policy = self.policy or await current_web_ingress_policy(db, context.tenant_id)
                    await record_answer(
                        db,
                        policy,
                        context,
                        conversation_id,
                        run_id,
                        message,
                        structured=result.structured_response,
                    )
                    await db.commit()
            except (GateRejected, SQLAlchemyError, OSError, ValueError):
                logger.warning("Could not persist answer observation for run %s", run_id)
        return response
