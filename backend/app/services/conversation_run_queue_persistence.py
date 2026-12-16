from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.conversation_gate.admission_versions import locked_web_publication, recheck_web_versions
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import Admitted
from app.conversation_gate.policy import product_path_integrated
from app.conversation_runs.sources import web_input_path
from app.models.agent import Agent
from app.models.conversation import INDEPENDENT_JOB_SOURCE
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services.ag_ui_queue_branch import bound_ag_ui_input
from app.services.conversation_run_queue_mutations import (
    lock_owned_conversation,
    queue_input_not_found,
    require_queue_executable,
)
from app.services.conversation_run_queue_payload import (
    JsonValue,
    matches_queue_payload,
    validate_queue_input_payload,
)
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy

QueueInputSource = Literal[
    "chat",
    "steer",
    "subagent_result",
    "parent_instruction",
    "conversation_message",
    "conversation_reply",
]


@dataclass(frozen=True, slots=True)
class InputSender:
    """The agent side that put an input here; all empty for what the user typed."""

    conversation_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class EnqueuedConversationInput:
    input: ConversationRunInput
    created: bool


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message)


async def enqueue_input(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    client_request_id: str,
    source: QueueInputSource,
    input_payload: dict[str, JsonValue],
    attachment_ids: list[uuid.UUID],
    checkpoint_id: str | None,
    priority: int,
) -> ConversationRunInput:
    return (
        await enqueue_input_with_result(
            db,
            conversation_id=conversation_id,
            context=context,
            client_request_id=client_request_id,
            source=source,
            input_payload=input_payload,
            attachment_ids=attachment_ids,
            checkpoint_id=checkpoint_id,
            priority=priority,
        )
    ).input


async def enqueue_input_with_result(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    client_request_id: str,
    source: QueueInputSource,
    input_payload: dict[str, JsonValue],
    attachment_ids: list[uuid.UUID],
    checkpoint_id: str | None,
    priority: int,
    input_id: uuid.UUID | None = None,
    sender: InputSender | None = None,
    delivery_key: str | None = None,
    job_child: bool = False,
    web_admission: Admitted | None = None,
    position: int | None = None,
) -> EnqueuedConversationInput:
    """Persist an idempotent input without allocating an active run.

    ``job_child``: the caller established that this input may enter an independent job's
    own conversation (its parent's follow-up); nothing else is queued there.
    """
    user_id = context.user_id
    input_payload = validate_queue_input_payload(input_payload)
    agent_id = await require_queue_executable(db, conversation_id, context)
    conversation = await lock_owned_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    if web_admission is not None:
        profile = await db.scalar(select(Agent.runtime_profile).where(Agent.id == agent_id))
        if profile is None:
            raise GateRejected(GateReason.STALE_POLICY)
        actual_path = web_input_path(conversation.source, profile)
        published, tenant_version = locked_web_publication(db, context.tenant_id)
        available = product_path_integrated("web_ingress")
        if (available or published) and actual_path != web_admission.scope.path:
            raise GateRejected(GateReason.STALE_POLICY)
        if actual_path == "web_ingress":
            if published and not available:
                raise GateRejected(GateReason.ROLLOUT_PAUSED)
            await recheck_web_versions(
                db, web_admission, tenant_version=tenant_version, published=published
            )
    if conversation.source == INDEPENDENT_JOB_SOURCE and not job_child:
        raise _conflict("Independent job conversations accept only approval resumes")
    await ensure_conversation_runtime_policy(db, ConversationPolicyTarget(conversation.id, context))
    existing = await db.scalar(
        select(ConversationRunInput).where(
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.client_request_id == client_request_id,
        )
    )
    attachment_values = [str(item) for item in attachment_ids]
    if existing is not None:
        submitted_checkpoint = existing.checkpoint_id
        if (
            submitted_checkpoint is not None
            and existing.source == "chat"
            and await db.scalar(select(bound_ag_ui_input(context, conversation.id, existing.id)))
        ):
            submitted_checkpoint = None
        same_request = (
            matches_queue_payload(existing.id, existing.input_payload, input_payload)
            and existing.attachment_ids == attachment_values
            and submitted_checkpoint == checkpoint_id
            and existing.source == source
        )
        if not same_request:
            raise _conflict("Client request id was already used for different input")
        return EnqueuedConversationInput(input=existing, created=False)

    if position is None:
        max_position = await db.scalar(
            select(func.max(ConversationRunInput.position)).where(
                ConversationRunInput.conversation_id == conversation_id
            )
        )
        position = (max_position or 0) + 1
    queued = ConversationRunInput(
        id=input_id or uuid.uuid4(),
        conversation_id=conversation.id,
        agent_id=agent_id,
        user_id=user_id,
        client_request_id=client_request_id,
        source=source,
        status="pending",
        priority=priority,
        position=position,
        revision=1,
        input_payload=input_payload,
        attachment_ids=attachment_values,
        checkpoint_id=checkpoint_id,
        sender_conversation_id=sender.conversation_id if sender else None,
        sender_run_id=sender.run_id if sender else None,
        sender_task_id=sender.task_id if sender else None,
        delivery_key=delivery_key,
    )
    db.add(queued)
    await db.flush()
    from app.services.execution_contract.chat import enqueue

    await enqueue(db, queued, context)
    return EnqueuedConversationInput(input=queued, created=True)


async def persist_direct_input(
    db: AsyncSession,
    *,
    run: ConversationRun,
    context: OrgContext,
    client_request_id: str,
    input_payload: dict[str, JsonValue],
    attachment_ids: list[uuid.UUID],
    source: str = "chat",
    checkpoint_id: str | None = None,
) -> ConversationRunInput:
    """Bind an accepted direct input (a message, or a stored command) to its created run."""
    conversation = await lock_owned_conversation(
        db, conversation_id=run.conversation_id, context=context
    )
    if run.user_id != context.user_id or run.agent_id != conversation.agent_id:
        raise queue_input_not_found()
    existing = await db.scalar(
        select(ConversationRunInput.id).where(
            ConversationRunInput.conversation_id == run.conversation_id,
            ConversationRunInput.client_request_id == client_request_id,
        )
    )
    if existing is not None:
        raise _conflict("Client request id was already used for a conversation input")
    max_position = await db.scalar(
        select(func.max(ConversationRunInput.position)).where(
            ConversationRunInput.conversation_id == run.conversation_id
        )
    )
    persisted = ConversationRunInput(
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        user_id=run.user_id,
        run_id=run.id,
        client_request_id=client_request_id,
        source=source,
        status="claimed",
        priority=0,
        position=(max_position or 0) + 1,
        revision=1,
        input_payload=input_payload,
        attachment_ids=[str(item) for item in attachment_ids],
        checkpoint_id=checkpoint_id,
        claimed_at=utc_now_naive(),
    )
    if (run.metadata_json or {}).get("execution_contract_version"):
        from app.services.execution_contract.admission import request_for_run

        req = await request_for_run(db, run.id)
        if not req:
            raise queue_input_not_found()
        persisted.execution_request_id = req.request_id
    db.add(persisted)
    await db.flush()
    if persisted.execution_request_id and run.source != "resume":
        req.input_id = persisted.id
        await db.flush()
    return persisted
