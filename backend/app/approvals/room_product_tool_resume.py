"""Reauthorize a requester's native tool approval for its original Room and selected resource."""

from __future__ import annotations

from contextlib import nullcontext
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunSource, resolve_agent_run_identity
from app.agent_runtime.room_actor_metadata import load_room_actor_metadata
from app.agent_runtime.room_clock_approval import (
    require_enabled_clock,
    room_clock_configs,
    selected_clock_id,
)
from app.approvals import service
from app.approvals.room_native_news_approval import NativeNewsApproval, from_native_news_approval
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_execution_preflight_current
from app.authz.room_execution_wait import room_approval_decision_audited
from app.authz.run_decisions import decisions_sealed, fresh_run_decision_scope
from app.authz.runtime_access_planner import RuntimeAccessPlanner
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.admission_versions import recheck_policy_dependencies
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_approval_checkpoint import (
    checked_room_approval_protocol,
    room_clock_policy_allows,
)
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_message_source import read_execution_text
from app.conversation_gate.room_news_approval import is_news_approval, news_approval_call
from app.conversation_gate.room_text import read_room_text_policy
from app.guardrails.pinning import admission_policy_for_run
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.schemas.conversation_resume import InputRespondParams


def _invalid() -> GateRejected:
    return GateRejected(GateReason.INVALID_ADMISSION)


async def product_wait_policy(
    db: AsyncSession, context: RoomExecutionContext, run_id: UUID
) -> GatePolicy | None:
    """Classify the pending turn from its original signed input and physical run pin."""
    if (
        context.access not in ("execute", "decision")
        or context.run_id != run_id
        or context.question_id is not None
        or not room_execution_preflight_current(db, context)
    ):
        raise _invalid()
    row = (
        await db.execute(
            select(RoomMessage, RoomAssignment.input_version, ConversationRun.metadata_json)
            .select_from(RoomAssignment)
            .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
            .join(RoomMessage, RoomMessage.id == RoomRequest.message_id)
            .join(RoomAssignmentRun, RoomAssignmentRun.assignment_id == RoomAssignment.id)
            .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
            .where(
                RoomAssignment.id == context.assignment_id,
                RoomAssignment.binding_id == context.binding_id,
                RoomRequest.id == context.request_id,
                RoomMessage.room_id == context.room_id,
                RoomMessage.org_id == context.org_id,
                RoomMessage.tenant_id == context.tenant_id,
                RoomMessage.author_user_id == context.user_id,
                ConversationRun.id == run_id,
                ConversationRun.conversation_id == context.conversation_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise _invalid()
    message, version, metadata = row
    source = await read_execution_text(db, message, version)
    recorded = admission_policy_for_run(metadata, context.tenant_id)
    if source.product != bool(recorded and recorded.surface == "room_text"):
        raise _invalid()
    if not source.product:
        return None
    from app.services.room_work_resume import room_parent_admission_policy

    if not room_clock_policy_allows(await read_room_text_policy(db, context.tenant_id)):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    policy = await room_parent_admission_policy(db, context, run_id)
    if policy != recorded or source.policy_semantic_digest != room_policy_semantic_digest(policy):
        raise _invalid()
    return policy


async def _require_registered_clock(
    db: AsyncSession, context: RoomExecutionContext, policy: GatePolicy, run_id: UUID
) -> None:
    await require_enabled_clock(db, context.tenant_id)
    actor = await load_room_actor_metadata(
        db, context, context.agent_id, root=True, clock_approval=True
    )
    if actor is None or (actor.user_id, actor.identity_mode) != (
        context.agent_owner_user_id,
        context.identity_mode,
    ):
        raise room_not_found()
    identity = resolve_agent_run_identity(
        agent_id=actor.id,
        agent_owner_user_id=actor.user_id,
        runtime_name=actor.runtime_name,
        identity_mode=actor.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=context.user_id,
    )
    if identity.credential_subject_user_id != context.credential_subject_user_id:
        raise room_not_found()
    with (
        nullcontext()
        if decisions_sealed()
        else fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY")
    ):
        plan = await RuntimeAccessPlanner(context, identity).plan(actor)
    clock_id = selected_clock_id(room_clock_configs(plan, policy, actor.middleware_configs))
    if clock_id is None:
        raise room_not_found()
    original = await db.scalar(
        select(ConversationRun.metadata_json["room_approval_clock_id"].as_string()).where(
            ConversationRun.id == run_id,
            ConversationRun.agent_id == actor.id,
            private_scope_predicate(ConversationRun, context),
            ConversationRun.conversation_id == context.conversation_id,
        )
    )
    if original != str(clock_id):
        raise _invalid()


def _check_review(approval: ApprovalRequest, slot: service.PendingInterrupt) -> None:
    if (
        approval.interrupt_id != slot.interrupt_id
        or approval.namespace != list(slot.namespace)
        or approval.args_digest != service.args_digest(slot.payload)
        or approval.actions != service.room_action_display(slot.payload)
    ):
        raise _invalid()


async def verify_product_tool_slot(
    db: AsyncSession,
    context: RoomExecutionContext,
    approval: ApprovalRequest,
    slot: service.PendingInterrupt,
    policy: GatePolicy,
) -> None:
    if (
        not room_execution_preflight_current(db, context)
        or context.access not in ("execute", "decision")
        or context.question_id is not None
        or context.tenant_id != policy.tenant_id
        or approval.run_id is None
        or (approval.kind, approval.source) != ("tool", "room")
        or (approval.tenant_id, approval.org_id, approval.conversation_id, approval.agent_id)
        != (context.tenant_id, context.org_id, context.conversation_id, context.agent_id)
        or approval.room_assignment_id != context.assignment_id
        or {approval.requester_user_id, approval.subject_user_id, approval.decider_user_id}
        != {context.user_id}
        or (approval.policy_version, approval.policy_hash)
        != (context.policy_version, context.policy_hash)
    ):
        raise _invalid()
    _check_review(approval, slot)
    await _check_native_tool(db, context, policy, slot, approval.run_id)


async def _check_native_tool(
    db: AsyncSession,
    context: RoomExecutionContext,
    policy: GatePolicy,
    slot: service.PendingInterrupt,
    run_id: UUID,
    *,
    first_store: bool = False,
) -> None:
    namespace = list(slot.namespace)
    envelope = {"interrupt_id": slot.interrupt_id, "namespace": namespace, "payload": slot.payload}
    current = await read_room_text_policy(db, context.tenant_id)
    if room_policy_semantic_digest(current) != room_policy_semantic_digest(policy):
        raise GateRejected(GateReason.STALE_POLICY)
    await recheck_policy_dependencies(db, current)
    if is_news_approval(slot.payload):
        from app.agent_runtime.room_news_connection import (
            require_run_news_connection,
            run_news_selection,
        )
        from app.approvals.room_news_dispatch import check_news_approval_pin

        if not isinstance(slot, NativeNewsApproval):
            raise _invalid()
        native = {k: v for k, v in slot.payload.items() if k != "interrupt_id"}
        checked_slot = from_native_news_approval(
            slot.interrupt_id, slot.payload, slot.namespace, native, slot.task_id
        )
        if checked_slot != slot:
            raise _invalid()
        # The root origin above verifies the slot and namespace. The current policy has
        # the original protection semantics, including its detector and mandatory rules.
        call = await news_approval_call(current, native)
        [action] = native["action_requests"]
        if call["args"] != action["args"]:
            raise _invalid()
        run = await db.get(ConversationRun, run_id)
        if run is None or (selection := run_news_selection(run)) is None:
            raise _invalid()
        await require_run_news_connection(db, context, run, selection.credential_id, active=True)
        await check_news_approval_pin(db, context, run, slot.interrupt_id, call, issue=first_store)
        return
    checked_room_approval_protocol(policy, envelope, namespace=namespace)
    checked_room_approval_protocol(current, envelope, namespace=namespace)
    await _require_registered_clock(db, context, current, run_id)


async def check_recorded_tool_approval(
    db: AsyncSession,
    context: RoomExecutionContext,
    run_id: UUID,
    pending: list[service.PendingInterrupt],
) -> None:
    """Check a native product pause before its requester-visible card is first stored."""
    policy = await product_wait_policy(db, context, run_id)
    if policy is None:
        return
    if len(pending) != 1 or context.access != "execute" or context.approval_id is not None:
        raise _invalid()
    await _check_native_tool(db, context, policy, pending[0], run_id, first_store=True)


def _checked_decision(
    approval: ApprovalRequest, slot: service.PendingInterrupt, params: InputRespondParams
) -> None:
    _check_review(approval, slot)
    expired = approval.status == "expired"
    if expired:
        if approval.channel != "expiry" or approval.decided_by is not None:
            raise _invalid()
    elif (
        approval.status not in ("approved", "rejected")
        or approval.channel != "inbox"
        or approval.decided_by != approval.decider_user_id
    ):
        raise _invalid()
    decision = "approve" if approval.status == "approved" else "reject"
    response = {
        "responses": [
            {
                "interrupt_id": slot.interrupt_id,
                "namespace": list(slot.namespace),
                "response": {"decisions": [{"type": decision}]},
            }
        ]
    }
    if (
        approval.decisions != [decision]
        or params.model_dump(mode="json", exclude_unset=True) != response
    ):
        raise _invalid()


async def check_tool_resume_admission(
    db: AsyncSession,
    context: RoomExecutionContext,
    approval: ApprovalRequest,
    slot: service.PendingInterrupt,
    params: InputRespondParams,
    policy: GatePolicy,
) -> None:
    if (
        context.access != "execute"
        or (approval.id, approval.run_id) != (context.approval_id, context.run_id)
        or approval.resumed_run_id is not None
        or not approval.room_resume_encrypted
        or not await room_approval_decision_audited(db, context)
    ):
        raise _invalid()
    _checked_decision(approval, slot, params)
    await verify_product_tool_slot(db, context, approval, slot, policy)


async def check_tool_worker_resume(
    db: AsyncSession,
    context: RoomExecutionContext,
    child: ConversationRun,
    parent: ConversationRun,
    slot: service.PendingInterrupt,
    respond: InputRespondParams,
    policy: GatePolicy,
) -> None:
    if (
        context.access != "execute"
        or context.approval_id is not None
        or (child.id, child.parent_run_id) != (context.run_id, parent.id)
    ):
        raise _invalid()
    approval = await db.scalar(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.room_assignment_id == context.assignment_id,
            ApprovalRequest.run_id == parent.id,
            ApprovalRequest.resumed_run_id == child.id,
            ApprovalRequest.interrupt_id == slot.interrupt_id,
            ApprovalRequest.room_resume_encrypted.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    if approval is None or not await room_approval_decision_audited(db, context, resumed=approval):
        raise _invalid()
    _checked_decision(approval, slot, respond)
    await verify_product_tool_slot(db, context, approval, slot, policy)
