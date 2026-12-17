"""One path for every memory write (memory policy plan 15, 5.3).

Order: secrets and high-risk personal data (reject) → erased text (reject) → exact
duplicate (keep the existing memory) → the write decision (``memory_policy``) → store a
record or a proposal. The memory screens and the agent's memory tools both come here; only
the origin differs, and the server decides it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.memory_paths import memory_access
from app.authz.memory_agent_access import shared_memory_agent_ids
from app.authz.memory_scope import memory_owned_by, private_memory_record_predicate
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.exceptions import ValidationError
from app.models.memory import (
    AgentMemorySettings,
    MemoryErasure,
    MemoryProposal,
    MemoryRecord,
)
from app.models.organization import Tenant
from app.schemas.memory import MemoryProposalCreate, MemoryRecordCreate
from app.services import memory_service
from app.services.memory_checks import content_fingerprint
from app.services.memory_digest import memory_digest
from app.services.memory_policy import (
    decide_record_write,
    effective_mode,
    mode_axes,
    tenant_memory_policy,
)
from app.services.memory_service import MemoryShape, WriteChannel
from app.services.memory_settings_reads import peek_user_settings

WriteResultKind = Literal["saved", "proposed", "duplicate", "rejected"]


@dataclass(frozen=True, slots=True)
class MemoryWrite:
    scope: Literal["user", "agent"]
    content: str
    reason: str | None = None
    agent_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    source_run_id: str | None = None
    shape: MemoryShape = MemoryShape()
    run_path: str = "chat"
    channel: WriteChannel = "direct"


@dataclass(frozen=True, slots=True)
class MemoryWriteResult:
    kind: WriteResultKind
    record: MemoryRecord | None = None
    proposal: MemoryProposal | None = None
    reason: str | None = None
    review_later: bool = False


async def _tenant_settings(db: AsyncSession, tenant_id: uuid.UUID) -> dict:
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == tenant_id))
    return dict(settings or {})


async def tenant_settings_for(db: AsyncSession, tenant_id: uuid.UUID) -> dict:
    """The tenant's settings (``kind`` and ``memory``) for the policy routes."""
    return await _tenant_settings(db, tenant_id)


async def _erased(db: AsyncSession, context: OrgContext, content: str) -> bool:
    digest = memory_digest(context.tenant_id, content)
    found = await db.scalar(
        select(MemoryErasure.id).where(
            memory_owned_by(MemoryErasure, context),
            MemoryErasure.content_digest == digest,
        )
    )
    return found is not None


async def _forget_erasure(db: AsyncSession, context: OrgContext, content: str) -> None:
    digest = memory_digest(context.tenant_id, content)
    rows = await db.scalars(
        select(MemoryErasure).where(
            memory_owned_by(MemoryErasure, context),
            MemoryErasure.content_digest == digest,
        )
    )
    for row in rows:
        await db.delete(row)


async def _duplicate(
    db: AsyncSession, context: OrgContext, write: MemoryWrite, shared: frozenset[uuid.UUID]
) -> MemoryRecord | None:
    """An active memory of the same scope with the same normalized text (always safe)."""
    agent = write.agent_id if write.scope == "agent" else None
    rows = await db.scalars(
        select(MemoryRecord).where(
            private_memory_record_predicate(context, shared),
            MemoryRecord.scope == write.scope,
            MemoryRecord.agent_id.is_(None) if agent is None else MemoryRecord.agent_id == agent,
            MemoryRecord.status == "active",
        )
    )
    wanted = content_fingerprint(write.content)
    return next((row for row in rows if content_fingerprint(row.content) == wanted), None)


async def _mode(
    db: AsyncSession, context: OrgContext, agent_id: uuid.UUID | None, *, peek: bool = False
):
    settings = (
        await peek_user_settings(db, context.user_id)
        if peek
        else await memory_service.get_user_settings(db, context.user_id)
    )
    tenant = tenant_memory_policy(await _tenant_settings(db, context.tenant_id))
    mode = effective_mode(
        memory_enabled=settings.memory_enabled,
        approval_mode=settings.approval_mode,
        legacy_write_policy=settings.memory_write_policy,
        tenant=tenant,
    )
    axes = mode_axes(mode, settings.approval_axes)
    if agent_id is not None:
        override = await db.scalar(
            select(AgentMemorySettings.memory_policy_override).where(
                AgentMemorySettings.agent_id == agent_id
            )
        )
        if override == "off":
            axes["records"] = "off"
        elif override == "ask" and axes["records"] == "auto":
            axes["records"] = "approve"
    return mode, axes, tenant


mode_for = _mode


async def write_memory(
    db: AsyncSession, *, context: OrgContext, write: MemoryWrite
) -> MemoryWriteResult:
    """Check, decide and store; raises ``ValidationError`` for text that may never be kept."""
    access = memory_access(write.run_path)
    attached = access.user_scope if write.scope == "user" else access.agent_scope
    if isinstance(context, RoomExecutionContext) or not attached:
        return MemoryWriteResult("rejected", reason="scope_not_attached")
    shared = await shared_memory_agent_ids(db, write.agent_id, context)
    if write.conversation_id is not None:
        await memory_service.validate_source_conversation(
            db,
            conversation_id=write.conversation_id,
            context=context,
            shared=shared,
        )
    checked = memory_service.check_text(write.content)
    mode, axes, tenant = await _mode(db, context, write.agent_id)
    if "contact" in checked.flags and not tenant.contacts_allowed:
        raise ValidationError("MEMORY_CONTACT_NOT_ALLOWED", "연락처는 기억으로 저장할 수 없습니다")
    policy = await memory_service.resolve_effective_policy(
        db, context=context, agent_id=write.agent_id, persist_defaults=False
    )
    if (
        policy.write_policy == "off"
        or axes["records"] == "off"
        or policy.allowed_scopes not in ("both", write.scope)
        or (write.run_path == "trigger" and policy.trigger_write_policy == "off")
    ):
        return MemoryWriteResult("rejected", reason="memory_write_disabled")
    if write.shape.origin == "user_stated":
        await _forget_erasure(db, context, write.content)
    elif await _erased(db, context, write.content):
        return MemoryWriteResult("rejected", reason="MEMORY_ERASED")
    existing = await _duplicate(db, context, write, shared)
    if existing is not None:
        return MemoryWriteResult("duplicate", record=existing)
    shape = memory_service.with_check(write.shape, checked)
    decision = decide_record_write(
        mode=mode,
        axes=axes,
        run_path=write.run_path,
        origin=shape.origin,
        flags=[name for name, on in (shape.flags or {}).items() if on],
        trigger_writes_enabled=policy.trigger_write_policy != "off",
    )
    if decision.outcome == "reject":
        return MemoryWriteResult("rejected", reason=decision.reason)
    if decision.outcome == "propose":
        if write.run_path == "trigger":
            shape = replace(shape, flags={**(shape.flags or {}), "scheduled_write": True})
        proposal = await memory_service.create_memory_proposal(
            db,
            context=context,
            payload=MemoryProposalCreate(
                scope=write.scope,
                content=write.content,
                reason=write.reason,
                agent_id=write.agent_id,
                conversation_id=write.conversation_id,
                source_run_id=write.source_run_id,
            ),
            channel=write.channel,
            shape=shape,
        )
        if proposal is None:
            return MemoryWriteResult("rejected", reason="agent_not_found")
        return MemoryWriteResult("proposed", proposal=proposal)
    if decision.review_later:
        shape = replace(shape, flags={**(shape.flags or {}), "review_later": True})
    channel = "direct" if shape.origin == "user_stated" else "auto_policy"
    record = await memory_service.create_memory_record(
        db,
        context=context,
        payload=MemoryRecordCreate(
            scope=write.scope,
            content=write.content,
            reason=write.reason,
            agent_id=write.agent_id,
            source_conversation_id=write.conversation_id,
            source_run_id=write.source_run_id,
        ),
        channel=write.channel,
        shape=replace(shape, approval_channel=channel),
        run_path=write.run_path,
    )
    if record is None:
        return MemoryWriteResult("rejected", reason="agent_not_found")
    return MemoryWriteResult("saved", record=record, review_later=decision.review_later)


__all__ = ["MemoryWrite", "MemoryWriteResult", "write_memory"]
