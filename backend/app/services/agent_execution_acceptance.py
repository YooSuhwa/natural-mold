"""Owned Agent execution acceptance extracted from ``agent_execution_owner`` (Task 10 I4).

Envelope validation, run creation, participant rows, and envelope binding, moved
unchanged; ``agent_execution_owner`` re-exports every name.
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, noload

from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import (
    acquire_execution_proof,
    held_conversation,
    lock_row,
    prepare_delivery_key,
)
from app.authz.organization_execution_proof import ExecutionTransactionProof
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.ingress import Admitted, admit_input, require_admitted
from app.conversation_gate.policy import GateScope, Sender, current_web_ingress_policy
from app.feature_settings import child_instructions_allowed
from app.models.agent import Agent
from app.models.agent_api import AgentApiRun
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.workflow import WorkflowStepRun
from app.services.agent_lifecycle_locks import AgentTreeSnapshot
from app.services.conversation_run_creation import create_run_from_locked_proof
from app.services.conversation_run_envelope_projection import (
    api_status_for_run,
    trigger_status_for_run,
    workflow_step_status_for_run,
)
from app.services.conversation_run_service import RunSource
from app.services.room_run_admission import (
    RoomRunAdmission,
    RoomRunOperation,
    issue_room_run_admission,
)
from app.tenancy.attribution import (
    RunAttribution,
    attribute_child,
    attribute_run,
)

type OwnedExecutionSource = Literal["chat", "api", "trigger", "workflow"]
type EnvelopeKind = Literal["api", "trigger", "workflow"]
type EnvelopeRow = AgentApiRun | AgentTriggerRun | WorkflowStepRun


class ExecutionOwnershipError(ValueError):
    """The requested business envelope cannot own the accepted execution."""


@dataclass(frozen=True, slots=True)
class ExecutionEnvelopeRef:
    kind: EnvelopeKind
    envelope_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class OwnedExecutionRequest:
    conversation_id: uuid.UUID
    root_agent_id: uuid.UUID
    context: OrgContext
    source: OwnedExecutionSource
    input_preview: str | None
    envelope: ExecutionEnvelopeRef | None = None
    run_source: RunSource | None = None
    parent_run_id: uuid.UUID | None = None
    interrupt_id: str | None = None
    run_metadata: dict[str, JsonValue] | None = None
    allow_legacy_resume: bool = False
    store_private_command: bool = False
    sender: Sender = "user"


@dataclass(frozen=True, slots=True)
class AcceptedParticipant:
    agent_id_snapshot: uuid.UUID
    role: Literal["root", "subagent"]
    path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OwnedExecutionAcceptance:
    run_id: uuid.UUID
    participants: tuple[AcceptedParticipant, ...]
    envelope: ExecutionEnvelopeRef | None


def _participant_paths(snapshot: AgentTreeSnapshot) -> Mapping[uuid.UUID, tuple[str, ...]]:
    paths: dict[uuid.UUID, tuple[str, ...]] = {snapshot.root_agent_id: ()}
    children: dict[uuid.UUID, list[uuid.UUID]] = {}
    for edge in snapshot.edges:
        children.setdefault(edge.parent_agent_id, []).append(edge.child_agent_id)
    pending = deque([snapshot.root_agent_id])
    while pending:
        parent_id = pending.popleft()
        for child_id in sorted(children.get(parent_id, ()), key=lambda item: item.bytes):
            parent_path = paths[parent_id]
            candidate = (
                (str(parent_id), str(child_id))
                if not parent_path
                else (*parent_path, str(child_id))
            )
            if child_id not in paths or candidate < paths[child_id]:
                paths[child_id] = candidate
                pending.append(child_id)
    return paths


async def _validated_envelope(
    db: AsyncSession,
    request: OwnedExecutionRequest,
    proof: ExecutionTransactionProof,
) -> EnvelopeRow | None:
    envelope = request.envelope
    if request.source == "chat":
        if envelope is not None:
            raise ExecutionOwnershipError("Chat execution cannot bind a business envelope")
        return None
    if envelope is None or envelope.kind != request.source:
        raise ExecutionOwnershipError("External execution requires its matching business envelope")
    if request.source == "api":
        row: EnvelopeRow | None = await lock_row(
            db,
            proof.cursor,
            LockClass.ENVELOPE,
            envelope.envelope_id,
            select(AgentApiRun)
            .options(
                load_only(
                    AgentApiRun.id,
                    AgentApiRun.user_id,
                    AgentApiRun.conversation_id,
                    AgentApiRun.conversation_run_id,
                    AgentApiRun.status,
                    raiseload=True,
                ),
                noload(AgentApiRun.deployment),
                noload(AgentApiRun.thread),
            )
            .where(AgentApiRun.id == envelope.envelope_id)
            .with_for_update(),
        )
    elif request.source == "workflow":
        row = await lock_row(
            db,
            proof.cursor,
            LockClass.ENVELOPE,
            envelope.envelope_id,
            select(WorkflowStepRun)
            .options(
                load_only(
                    WorkflowStepRun.id,
                    WorkflowStepRun.agent_id,
                    WorkflowStepRun.user_id,
                    WorkflowStepRun.conversation_id,
                    WorkflowStepRun.conversation_run_id,
                    WorkflowStepRun.status,
                    raiseload=True,
                )
            )
            .where(WorkflowStepRun.id == envelope.envelope_id)
            .with_for_update(),
        )
    else:
        row = await lock_row(
            db,
            proof.cursor,
            LockClass.ENVELOPE,
            envelope.envelope_id,
            select(AgentTriggerRun)
            .options(
                load_only(
                    AgentTriggerRun.id,
                    AgentTriggerRun.agent_id,
                    AgentTriggerRun.user_id,
                    AgentTriggerRun.conversation_id,
                    AgentTriggerRun.conversation_run_id,
                    AgentTriggerRun.status,
                    raiseload=True,
                ),
                noload(AgentTriggerRun.trigger),
                noload(AgentTriggerRun.conversation),
            )
            .where(AgentTriggerRun.id == envelope.envelope_id)
            .with_for_update(),
        )
    if (
        row is None
        or row.conversation_id != request.conversation_id
        or row.user_id != request.context.user_id
    ):
        raise ExecutionOwnershipError(
            "Execution envelope does not belong to the accepted conversation"
        )
    if row.conversation_run_id is not None:
        raise ExecutionOwnershipError("Execution envelope already has a durable owner")
    conversation_matches = await db.scalar(
        select(Conversation.id).where(
            Conversation.id == row.conversation_id,
            Conversation.agent_id == request.root_agent_id,
            Conversation.user_id == request.context.user_id,
            Conversation.org_id == request.context.org_id,
            Conversation.tenant_id == request.context.tenant_id,
        )
    )
    if conversation_matches is None:
        raise ExecutionOwnershipError(
            "Execution envelope provenance does not match the accepted Agent"
        )
    if isinstance(row, AgentTriggerRun | WorkflowStepRun) and row.agent_id != request.root_agent_id:
        raise ExecutionOwnershipError(
            "Business envelope provenance does not match the accepted Agent"
        )
    return row


def _bind_envelope(
    row: EnvelopeRow,
    envelope: ExecutionEnvelopeRef,
    run: ConversationRun,
) -> None:
    row.conversation_run_id = run.id
    if envelope.kind == "api":
        row.status = api_status_for_run(run.status)
    elif envelope.kind == "workflow":
        row.status = workflow_step_status_for_run(run.status)
    else:
        row.status = trigger_status_for_run(run.status)


def _participant_attribution(
    root: RunAttribution, agents: Mapping[uuid.UUID, Agent], item: AcceptedParticipant
) -> RunAttribution:
    if item.role == "root":
        return root
    return attribute_child(root, agents[item.agent_id_snapshot])


def _preview_value(request: OwnedExecutionRequest) -> tuple[GateScope, dict[str, object]]:
    scope = GateScope.from_context(
        request.context, request.conversation_id, "preview", request.source, sender=request.sender
    )
    return scope, {
        "root_agent_id": str(request.root_agent_id),
        "run_source": request.run_source,
        "parent_run_id": str(request.parent_run_id) if request.parent_run_id else None,
        "interrupt_id": request.interrupt_id,
        "input_preview": request.input_preview,
        "run_metadata": request.run_metadata,
    }


async def admit_chat_execution(
    db: AsyncSession, request: OwnedExecutionRequest
) -> OwnedExecutionAcceptance:
    if isinstance(request.context, RoomExecutionContext):
        raise room_not_found()
    if request.source != "chat":
        raise ExecutionOwnershipError("Expected a chat execution")
    scope, body = _preview_value(request)
    checked, proof = await admit_input(
        await current_web_ingress_policy(db, scope.tenant_id), scope, body
    )
    return await accept_owned_execution(
        db,
        replace(request, input_preview=checked["input_preview"]),
        admitted=proof,
        policy_version=proof.policy_version,
    )


async def admit_room_input_execution(
    db: AsyncSession, context: RoomExecutionContext
) -> OwnedExecutionAcceptance:
    return await _admit_room_execution(db, context, "chat")


async def admit_room_resume_execution(
    db: AsyncSession, context: RoomExecutionContext
) -> OwnedExecutionAcceptance:
    return await _admit_room_execution(db, context, "resume")


async def _admit_room_execution(
    db: AsyncSession, context: RoomExecutionContext, operation: RoomRunOperation
) -> OwnedExecutionAcceptance:
    if not isinstance(context, RoomExecutionContext):
        raise room_not_found()
    proof = await acquire_execution_proof(
        db, context, root_agent_id=context.agent_id, conversation_ids=(context.conversation_id,)
    )
    admission = await issue_room_run_admission(db, proof, context, operation)
    request = OwnedExecutionRequest(
        context.conversation_id,
        context.agent_id,
        context,
        source="chat",
        input_preview=None,
        run_source=operation,
        parent_run_id=context.run_id,
        interrupt_id=admission.interrupt_id,
        run_metadata=admission.metadata,
    )
    return await _accept_execution(db, request, proof, room_admission=admission)


async def accept_owned_execution(
    db: AsyncSession,
    request: OwnedExecutionRequest,
    *,
    admitted: Admitted | None = None,
    policy_version: str | None = None,
) -> OwnedExecutionAcceptance:
    """Accept one run, its full tree, and its business link under lifecycle locks.

    The canonical execution proof (parent/member/User prefix, Agent tree,
    Conversation) is obtained before the envelope is validated or the run is
    created; every later lock follows the proof's cursor.
    """
    if isinstance(request.context, RoomExecutionContext):
        raise room_not_found()
    if request.source in ("chat", "channel"):
        request = replace(request, run_metadata=deepcopy(request.run_metadata))
        scope, body = _preview_value(request)
        require_admitted(admitted, scope, body, policy_version=policy_version)
    if request.store_private_command:
        await prepare_delivery_key(db, request.context)
    proof = await acquire_execution_proof(
        db,
        request.context,
        root_agent_id=request.root_agent_id,
        conversation_ids=(request.conversation_id,),
    )
    return await _accept_execution(db, request, proof)


async def _accept_execution(
    db: AsyncSession,
    request: OwnedExecutionRequest,
    proof: ExecutionTransactionProof,
    *,
    room_admission: RoomRunAdmission | None = None,
) -> OwnedExecutionAcceptance:
    executable = await load_agent_tree_for_execution(
        db, AgentExecutionTarget(request.root_agent_id, request.context, run=True)
    )
    envelope = await _validated_envelope(db, request, proof)
    agents = {agent.id: agent for agent in executable.agents}
    source = (
        "trigger"
        if room_admission and room_admission.context.automation_event_id
        else request.source
    )
    attribution = attribute_run(source, request.context, agents[request.root_agent_id])
    operation = request.run_source
    if operation is None:
        operation = "chat" if request.source == "chat" else "start"
    run = await create_run_from_locked_proof(
        db,
        proof,
        conversation_id=request.conversation_id,
        agent_id=request.root_agent_id,
        context=request.context,
        source=operation,
        input_preview=request.input_preview,
        parent_run_id=request.parent_run_id,
        interrupt_id=request.interrupt_id,
        metadata=request.run_metadata,
        allow_legacy_resume=request.allow_legacy_resume,
        attribution=attribution,
        room_admission=room_admission,
    )
    root_only = False
    if request.source == "chat" and agents[request.root_agent_id].is_moldy_managed:
        conversation = held_conversation(db, request.conversation_id, context=request.context)
        if conversation is None:
            raise ExecutionOwnershipError("Missing locked execution conversation")
        root_only = conversation.source == INDEPENDENT_JOB_SOURCE
    paths = _participant_paths(executable.snapshot)
    participants = tuple(
        AcceptedParticipant(
            member.agent_id,
            "root" if member.agent_id == request.root_agent_id else "subagent",
            paths[member.agent_id],
        )
        for member in executable.snapshot.members
        if not root_only or member.agent_id == request.root_agent_id
    )
    child_modes: dict[uuid.UUID, str | None] = {}
    if request.source == "chat":
        if room_admission is not None:
            child_modes = {agent_id: agent.identity_mode for agent_id, agent in agents.items()}
        elif run.source == "resume":
            if run.parent_run_id is not None:
                prior = await db.execute(
                    select(
                        ConversationRunAgent.agent_id_snapshot,
                        ConversationRunAgent.identity_mode_at_accept,
                    ).where(ConversationRunAgent.run_id == run.parent_run_id)
                )
                child_modes = dict(prior.tuples().all())
        elif await child_instructions_allowed(db, request.context):
            child_modes = {agent_id: agent.identity_mode for agent_id, agent in agents.items()}
    db.add_all(
        [
            ConversationRunAgent(
                run_id=run.id,
                agent_id=item.agent_id_snapshot,
                agent_id_snapshot=item.agent_id_snapshot,
                role=item.role,
                path=list(item.path),
                identity_mode_at_accept=child_modes.get(item.agent_id_snapshot),
                **_participant_attribution(attribution, agents, item).participant_columns(),
            )
            for item in participants
        ]
    )
    if envelope is not None and request.envelope is not None:
        _bind_envelope(envelope, request.envelope, run)
    await db.flush()
    if request.source == "chat" and room_admission is None:
        from fastapi import HTTPException

        from app.services.execution_contract.chat import bind_chat
        from app.services.execution_contract.identity import ContractError

        try:
            if agents[request.root_agent_id].is_moldy_managed:
                from app.services.moldy_context import pin_main_read

                await pin_main_read(db, request.context, run)
            await bind_chat(db, run, request.context)
        except ContractError as exc:
            raise HTTPException(409, "기존 요청의 실행 조건을 다시 확인해 주세요.") from exc
    return OwnedExecutionAcceptance(run.id, participants, request.envelope)
