"""Conversation run creation and state machine extracted from ``conversation_run_service``.

Task 10 I4: ``create_run`` plus the run status vocabulary, transition, cancel-intent,
and heartbeat writes, moved unchanged.
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import RuntimePolicySnapshotError
from app.agent_runtime.tool_manifest import inherited_manifest
from app.approvals.emergency import refuse_run
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.execution_lock_cursor import ExecutionProofError
from app.authz.execution_transaction_tracker import inserted_in_transaction
from app.authz.org_context import OrgContext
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
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.fence import APPROVAL_STEP_KEY
from app.conversation_runs.automatic import INBOX_SOURCE_KEY
from app.conversation_runs.sources import PARENT_INSTRUCTION
from app.exceptions import AppError, ConflictError
from app.models.conversation import INDEPENDENT_JOB_SOURCE, ROOM_SOURCE, Conversation
from app.models.conversation_run import (
    FEATURE_SNAPSHOT,
    RUN_OPERATIONS,
    ConversationRun,
    RunOperation,
)
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services.conversation_runtime_policy import (
    copy_snapshot_to_run,
    ensure_conversation_runtime_policy_from_locked_proof,
    require_parent_snapshot_match,
)
from app.services.room_run_admission import RoomRunAdmission, require_room_run_admission
from app.services.run_feature_settings import capture_run_features
from app.tenancy.attribution import RunAttribution
from app.tenancy.limits import admit_run


def run_service_attr(name: str) -> Any:
    """Return ``conversation_run_service.<name>`` as currently bound."""

    from app.services import conversation_run_service

    return getattr(conversation_run_service, name)


RunSource = RunOperation
RunStatus = Literal[
    "queued",
    "running",
    "interrupted",
    "canceling",
    "canceled",
    "completed",
    "failed",
    "stale",
]

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "failed", "stale", "canceling"},
    "running": {"completed", "failed", "interrupted", "canceling", "stale"},
    "canceling": {"canceled", "failed", "stale"},
    "completed": set(),
    "failed": set(),
    "interrupted": set(),
    "canceled": set(),
    "stale": set(),
}


def utc_now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message)


def _is_active_run_unique_violation(exc: IntegrityError) -> bool:
    text = f"{exc} {getattr(exc, 'orig', '')}".lower()
    return "uq_conversation_runs_active_conversation" in text or (
        "unique constraint failed" in text and "conversation_runs.conversation_id" in text
    )


async def create_run(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    context: OrgContext,
    source: RunSource,
    input_preview: str | None,
    parent_run_id: uuid.UUID | None = None,
    interrupt_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    allow_legacy_resume: bool = False,
) -> ConversationRun:
    """Compatibility gateway for direct legacy callers (not a late fallback).

    The first call in a clean root transaction acquires the canonical prefix and
    locks the complete UUID-sorted batch of this user's conversations with the
    Agent before any Run access; later calls in the transaction reuse exactly
    those resources. A conversation outside the batch is denied, never added.
    """
    if isinstance(context, RoomExecutionContext):
        raise room_not_found()
    proof = live_proof(db)
    if proof is not None and not proof.covers_conversation(conversation_id):
        with contextlib.suppress(ExecutionProofError):
            await extend_proof_conversation(db, proof, context, conversation_id)
    if proof is None:
        batch = tuple(
            await db.scalars(
                select(Conversation.id).where(
                    Conversation.agent_id == agent_id,
                    execution_conversation_predicate(context),
                )
            )
        )
        try:
            proof = await acquire_execution_proof(
                db, context, root_agent_id=agent_id, conversation_ids=batch
            )
        except AppError:
            raise HTTPException(status_code=404, detail="Conversation not found") from None
    return await create_run_from_locked_proof(
        db,
        proof,
        conversation_id=conversation_id,
        agent_id=agent_id,
        context=context,
        source=source,
        input_preview=input_preview,
        parent_run_id=parent_run_id,
        interrupt_id=interrupt_id,
        metadata=metadata,
        allow_legacy_resume=allow_legacy_resume,
    )


async def _job_stopped(db: AsyncSession, conversation_id: uuid.UUID) -> bool:
    """The task this conversation belongs to was cancelled or ran out of time."""
    from app.models.independent_chat_job import IndependentChatJob

    stopped = await db.scalar(
        select(IndependentChatJob.id)
        .where(
            IndependentChatJob.child_conversation_id == conversation_id,
            IndependentChatJob.cancel_requested_at.is_not(None)
            | IndependentChatJob.timed_out_at.is_not(None),
        )
        .execution_options(autoflush=False)
    )
    return stopped is not None


async def create_run_from_locked_proof(
    db: AsyncSession,
    proof: ExecutionTransactionProof,
    *,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    context: OrgContext,
    source: RunSource,
    input_preview: str | None,
    parent_run_id: uuid.UUID | None = None,
    interrupt_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    allow_legacy_resume: bool = False,
    attribution: RunAttribution | None = None,
    room_admission: RoomRunAdmission | None = None,
) -> ConversationRun:
    proof.require_live(db)
    proof.require_scope(execution_scope(context))
    if not proof.covers_conversation(conversation_id):
        visible = await db.scalar(
            select(Conversation.id)
            .where(
                Conversation.id == conversation_id,
                Conversation.agent_id == agent_id,
                execution_conversation_predicate(context),
            )
            .execution_options(autoflush=False)
        )
        if visible is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        raise ExecutionProofError("execution_scope_expansion_denied")
    conversation = held_conversation(db, conversation_id, context=context)
    if conversation is None or conversation.agent_id != agent_id:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conversation.source == ROOM_SOURCE:
        require_room_run_admission(
            room_admission,
            proof,
            context,
            conversation_id=conversation.id,
            agent_id=agent_id,
            source=source,
            input_preview=input_preview,
            parent_run_id=parent_run_id,
            interrupt_id=interrupt_id,
            metadata=metadata,
            allow_legacy_resume=allow_legacy_resume,
            attribution=attribution,
        )
    elif isinstance(context, RoomExecutionContext) or room_admission is not None:
        raise room_not_found()
    if source not in RUN_OPERATIONS:
        raise ConflictError("UNSUPPORTED_RUN_SOURCE", "Unrecognized conversation run operation.")
    if conversation.source == INDEPENDENT_JOB_SOURCE:
        new_child = source in {"chat", "start"} and inserted_in_transaction(
            db, Conversation.__tablename__, conversation.id
        )
        follow_up = (
            source == "chat"
            and (metadata or {}).get(INBOX_SOURCE_KEY) == PARENT_INSTRUCTION
            and "queue_input_id" in (metadata or {})
        )
        if not new_child and not follow_up and (source != "resume" or parent_run_id is None):
            raise _conflict("Independent work can only resume its own interrupted run")
        if follow_up and await _job_stopped(db, conversation.id):
            raise _conflict("Stopped independent work does not start again")
        if parent_run_id is not None and source == "resume":
            from app.authz.independent_job_execution import require_independent_resume_ready

            await require_independent_resume_ready(db, conversation_id, parent_run_id, context)
    await refuse_run(db, tenant_id=conversation.tenant_id, agent_id=agent_id)

    try:
        _, _, runtime_policy = await ensure_conversation_runtime_policy_from_locked_proof(
            db, proof, ConversationPolicyTarget(conversation.id, context)
        )
    except RuntimePolicySnapshotError as exc:
        raise ConflictError(exc.code, exc.code) from None

    active = await run_service_attr("get_active_run")(
        db, conversation_id=conversation_id, context=context
    )
    if active is not None:
        raise _conflict("Conversation already has an active run")

    team_resume = False
    interrupted_parent = None
    if source == "resume":
        if parent_run_id is None:
            if not allow_legacy_resume or not interrupt_id:
                raise _conflict("Resume run requires an interrupted parent run")
            existing_legacy_resume = await db.execute(
                select(ConversationRun)
                .where(
                    ConversationRun.conversation_id == conversation_id,
                    private_run_predicate(context),
                    ConversationRun.source == "resume",
                    ConversationRun.parent_run_id.is_(None),
                    ConversationRun.interrupt_id == interrupt_id,
                )
                .limit(1)
            )
            if existing_legacy_resume.scalar_one_or_none() is not None:
                raise _conflict("Legacy interrupted run was already resumed")
        else:
            latest = await run_service_attr("_latest_interrupted_run")(
                db,
                conversation_id=conversation_id,
                context=context,
            )
            if latest is None or latest.id != parent_run_id:
                raise _conflict("Resume run must target the latest interrupted run")
            if (
                room_admission is None
                and latest.interrupt_id
                and latest.interrupt_id != interrupt_id
            ):
                raise _conflict("Resume interrupt id does not match the interrupted run")
            from app.team.parking import RESUME, WAIT, permitted_parent

            team_resume = WAIT in (latest.metadata_json or {})
            if team_resume != (permitted_parent.get() == latest.id) or team_resume != (
                RESUME in (metadata or {})
            ):
                raise _conflict("Resume does not match the pending decision")
            interrupted_parent = latest
            if latest.metadata_json and "basic_tools_v2" in latest.metadata_json:
                metadata = {
                    **(metadata or {}),
                    "basic_tools_v2": latest.metadata_json["basic_tools_v2"],
                }
            if (latest.metadata_json or {}).get(APPROVAL_STEP_KEY) is True:
                metadata = {**(metadata or {}), APPROVAL_STEP_KEY: True}
            if inherited := inherited_manifest(latest.metadata_json):
                metadata = {**(metadata or {}), **inherited}
            try:
                require_parent_snapshot_match(latest, runtime_policy)
            except RuntimePolicySnapshotError as exc:
                raise ConflictError(exc.code, exc.code) from None

    await admit_run(db, attribution, enforce=source != "resume" or team_resume)
    if attribution is None or attribution.run_source == "CHAT":
        metadata = {**(metadata or {}), FEATURE_SNAPSHOT: capture_run_features(proof, context)}
    run = ConversationRun(
        conversation_id=conversation.id,
        agent_id=agent_id,
        user_id=context.user_id,
        parent_run_id=parent_run_id,
        source=source,
        status="queued",
        is_active=True,
        interrupt_id=interrupt_id if source == "resume" else None,
        input_preview=(input_preview[:500] if input_preview else None),
        metadata_json=metadata,
        **(
            attribution.run_columns()
            if attribution is not None
            else {"org_id": context.org_id, "tenant_id": context.tenant_id}
        ),
    )
    copy_snapshot_to_run(run, runtime_policy)
    db.add(run)
    try:
        await db.flush()
    except IntegrityError as exc:
        if _is_active_run_unique_violation(exc):
            await db.rollback()
            raise _conflict("Conversation already has an active run") from exc
        raise
    if room_admission is not None:
        return run
    from app.services.conversation_goal_worker import capture_new_run

    await capture_new_run(
        db, conversation=conversation, run=run, interrupted_parent=interrupted_parent
    )
    from app.services.conversation_run_steers import release_held_steers

    await release_held_steers(
        db, conversation=conversation, run=run, interrupted_parent=interrupted_parent
    )
    return run
