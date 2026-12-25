"""Atomically accept a verified continuation of an interrupted conversation run."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ag_ui.core import ResumeEntry
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.dependencies import CurrentUser
from app.models.conversation import Conversation
from app.services import chat_service
from app.services.ag_ui_commands import (
    PROJECTION_VERSION,
    AgUiRunBinding,
    CommandAdmission,
    bind_command,
)
from app.services.ag_ui_deferred_delivery import seal_ag_ui_delivery
from app.services.ag_ui_resume import claim_verified_resume, verify_ag_ui_resume
from app.services.agent_execution_owner import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_audit_service import record_conversation_audit
from app.services.conversation_resume_types import (
    resume_decision_metadata,
    resume_run_interrupt_id,
)
from app.services.conversation_session_consent import (
    SessionConsentPayload,
    SessionConsentTarget,
    apply_session_consent_decisions,
)
from app.services.tool_connection_wait_queue import supersede_answered_waits


async def accept_resume(
    db: AsyncSession,
    *,
    context: OrgContext,
    user: CurrentUser,
    conversation: Conversation,
    request: Request | None,
    entries: Sequence[ResumeEntry],
    admission: CommandAdmission,
    audit_metadata: Mapping[str, str] | None = None,
    approval_channel: str = "chat",
) -> AgUiRunBinding:
    """Verify the answers against the pending checkpoint and create the resume run.

    The user's own answer from the run's card ends the run's ``waiting``/``verifying``
    checkpoint wait as ``superseded`` in this transaction, after the conversation lock
    (3-1, 3-A19); the server's own resume or cancel of a wait (its ``connection_run_id``)
    and a ``continuing`` wait are left as they are. ``audit_metadata`` joins the message
    audit row (a server command's ``tool_connection_wait_id``)."""
    from app.conversation_gate.tool_tickets import HEADER

    verified = await verify_ag_ui_resume(
        db,
        conversation=conversation,
        context=context,
        entries=entries,
        tickets=request.headers.get(HEADER) if request is not None else None,
    )
    from app.services.moldy_access_run import guard_resume

    await guard_resume(db, context, verified.parent_run, verified.resume)
    await supersede_answered_waits(
        db, context, verified.parent_run.id, public_run_id=admission.public_run_id
    )
    agent_id = await chat_service.prepare_resumed_conversation(
        db,
        conversation.id,
        context,
        verified.resume,
        verified.pending_interrupts,
        commit_policy_snapshot=False,
    )
    parent = verified.parent_run
    from app.conversation_gate.ingress import inspect_public_run_id
    from app.guardrails.pinning import ADMISSION_METADATA_KEY, admission_policy_for_run

    policy = admission_policy_for_run(parent.metadata_json, context.tenant_id)
    if policy is not None:
        await inspect_public_run_id(policy, admission.public_run_id)
    interrupt_id = resume_run_interrupt_id(verified.resume, parent.interrupt_id)
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=conversation.id,
            root_agent_id=agent_id,
            context=context,
            source="chat",
            run_source="resume",
            input_preview=None,
            parent_run_id=parent.id,
            interrupt_id=interrupt_id,
            run_metadata={
                "ag_ui_projection_version": PROJECTION_VERSION,
                "protocol": "langgraph_v3",
                **({ADMISSION_METADATA_KEY: policy.to_snapshot()} if policy else {}),
                "parent_run_id": str(parent.id),
                **resume_decision_metadata(verified.resume, verified.pending_interrupts),
            },
        ),
    )
    await claim_verified_resume(
        db,
        verified=verified,
        actor_id=user.id,
        resumed_run_id=accepted.run_id,
        channel=approval_channel,
    )
    consented_tools = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation.id, context),
        SessionConsentPayload(verified.resume, verified.pending_interrupts),
    )
    await chat_service.touch_conversation(db, conversation.id, context)
    await record_conversation_audit(
        db,
        request=request,
        user=user,
        action="conversation.message_resume",
        conversation_id=conversation.id,
        agent_id=agent_id,
        metadata={
            "source": "ag_ui",
            "interrupt_id": interrupt_id,
            **({"consented_tools": consented_tools} if consented_tools else {}),
            **(audit_metadata or {}),
        },
    )
    private_delivery = await seal_ag_ui_delivery(
        db,
        context=context,
        conversation_id=conversation.id,
        public_run_id=admission.public_run_id,
        run_id=accepted.run_id,
        source="resume",
        parent_run_id=parent.id,
        checkpoint_id=verified.checkpoint_id,
        policy=policy,
        payload={
            "response": verified.input_payload,
            **({"privateInputs": verified.private_inputs} if verified.private_inputs else {}),
            "interruptIds": [entry["id"] for entry in verified.pending_interrupts],
            "approvalRequestIds": {
                key: str(value) for key, value in verified.approval_request_ids.items()
            },
            "inheritedApprovalRequestIds": {
                key: [str(identifier) for identifier in identifiers]
                for key, identifiers in verified.inherited_approval_request_ids.items()
            },
        },
    )
    return await bind_command(
        db,
        admission,
        run_id=accepted.run_id,
        checkpoint_id=verified.checkpoint_id,
        delivery_encrypted=private_delivery,
    )
