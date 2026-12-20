"""Prepare web changes without locks. Rebind them under the execution lock before writing."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Literal
from uuid import UUID, uuid5

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_scope import require_private_conversation
from app.authz.conversation_steer_scope import steer_run_actor_scope
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_query
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.admission_versions import (
    recheck_detector_version,
    recheck_policy_dependencies,
)
from app.conversation_gate.decisions import GateReason, GateRejected, record_decision
from app.conversation_gate.ingress import (
    Admitted,
    admit,
    admit_queue_change,
    inspect_text,
    require_admitted,
)
from app.conversation_gate.policy import GatePolicy, GateScope, current_web_ingress_policy
from app.conversation_runs.inbox import UserSteer, inbox_gate_value
from app.conversation_runs.sources import web_input_path
from app.feature_settings import CHAT_STEER, effective_setting
from app.guardrails.pinning import (
    admission_policy_for_input,
    admission_policy_for_run,
    queue_admission_policy,
)
from app.models.agent import Agent
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.web_change_receipt import WebChangeReceipt
from app.schemas.moldy import MainContext
from app.services.ag_ui_queue_edit import public_queue_edit
from app.services.ag_ui_request_digest import ReceiptDigests, ag_ui_request_digest, receipt_digests

Operation = Literal["steer", "queue_edit", "apply", "promote"]


def conflict() -> HTTPException:
    return HTTPException(409, detail={"code": "WEB_CHANGE_CONFLICT"})


@dataclass(frozen=True, slots=True)
class WorkAddress:
    main_conversation_id: UUID
    main_generation: int
    context_revision: int
    checkpoint_id: str | None
    work_id: UUID
    step_id: UUID
    revision: int
    instruction_revision: int
    parent_conversation_id: UUID
    parent_run_id: UUID
    job_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Change:
    operation: Operation
    conversation_id: UUID
    action_id: UUID
    input_id: UUID | None = None
    revision: int | None = None
    run_id: UUID | None = None
    queue_if_completed: bool = False
    work: WorkAddress | None = None
    main: MainContext | None = None

    @property
    def independent(self) -> bool:
        return self.work is not None and self.work.job_id is not None

    def identity(self, ctx: OrgContext) -> list[str]:
        return [
            str(v)
            for v in (
                ctx.tenant_id,
                ctx.org_id,
                ctx.user_id,
                self.conversation_id,
                self.operation,
                self.action_id,
                self.input_id,
                self.revision,
                self.run_id,
                self.queue_if_completed,
                self.work,
                *((self.main.model_dump_json(),) if self.main else ()),
            )
        ]

    @property
    def delivery_id(self) -> UUID:
        if self.operation == "apply" and self.input_id is not None:
            return uuid5(self.input_id, f"apply:{self.revision}:{self.run_id}")
        return self.action_id


@dataclass(frozen=True, slots=True)
class Basis:
    agent_id: UUID
    branch: str | None
    source: GatePolicy | None
    target: GatePolicy | None
    current: GatePolicy
    previous: str | None

    @property
    def policies(self) -> tuple[GatePolicy, ...]:
        return tuple(
            dict.fromkeys(
                p for p in (self.source, self.target, self.current) if p and p.mode != "off"
            )
        )

    def binding(self, change: Change, ctx: OrgContext, digests: ReceiptDigests) -> str:
        return ag_ui_request_digest(
            [
                change.identity(ctx),
                str(self.agent_id),
                self.branch,
                self.source.version if self.source else None,
                self.target.version if self.target else None,
                self.current.version,
                self.previous,
                list(digests.select(None)),
            ]
        )


@dataclass(frozen=True, slots=True)
class CheckedChange:
    change: Change
    basis: Basis
    digests: ReceiptDigests = field(repr=False)
    proof: Admitted = field(repr=False)
    payload: dict[str, JsonValue] = field(repr=False)
    steer: UserSteer | None = field(repr=False)
    redacted: bool

    def verify(self, ctx: OrgContext, change: Change, value: dict[str, JsonValue]) -> None:
        if change != self.change:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        binding = self.basis.binding(change, ctx, self.digests)
        if self.steer:
            if self.steer.change_binding != binding or self.steer.context != ctx:
                raise GateRejected(GateReason.INVALID_ADMISSION)
            scope, body = inbox_gate_value(self.steer)
            if body != value:
                raise GateRejected(GateReason.INVALID_ADMISSION)
        else:
            scope = GateScope.from_context(
                ctx, change.conversation_id, "inbox", "chat", path="web_ingress"
            )
            body = {"change_binding": binding, "input": value}
        require_admitted(self.proof, scope, body, policy_version=self.basis.current.version)


async def _basis(
    db: AsyncSession,
    ctx: OrgContext,
    change: Change,
    conversation: Conversation,
    row: ConversationRunInput | None,
    run: ConversationRun | None,
) -> Basis:
    profile = await db.scalar(
        select(Agent.runtime_profile).where(Agent.id == conversation.agent_id)
    )
    if (
        not conversation.agent_id
        or not profile
        or (
            conversation.source != INDEPENDENT_JOB_SOURCE
            if change.independent
            else web_input_path(conversation.source, profile) != "web_ingress"
        )
        or profile != "standard"
        or (row and row.agent_id != conversation.agent_id)
        or (run and run.agent_id != conversation.agent_id)
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    if row and (row.status != "pending" or row.revision != change.revision):
        raise conflict()
    source = admission_policy_for_input(row, ctx) if row else None
    target = admission_policy_for_run(run.metadata_json, ctx.tenant_id) if run else None
    current = await current_web_ingress_policy(db, ctx.tenant_id)
    if change.independent:
        from app.conversation_gate.web_work import parent_policy

        if not change.work or not run or row:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        source = await parent_policy(
            db,
            ctx,
            conversation,
            run,
            job_id=change.work.job_id,
            parent_id=change.work.parent_conversation_id,
            parent_run_id=change.work.parent_run_id,
        )
        target = target or current
    elif run is not None and target is None and current.mode == "off":
        target = current
    if row and (not source or source.mode == "off"):
        await queue_admission_policy(db, row, ctx, conversation_source=conversation.source)
    basis = Basis(
        conversation.agent_id,
        conversation.active_branch_checkpoint_id,
        source,
        target,
        current,
        ag_ui_request_digest(
            [
                row.input_payload,
                row.source,
                row.priority,
                row.attachment_ids,
                row.image_description_admission,
                row.checkpoint_id,
            ]
        )
        if row
        else None,
    )
    if (
        basis.policies or change.work or change.main
    ) and not settings.conversation_gate_web_enabled:
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    if basis.policies:
        if run and (not target or target.mode == "off"):
            raise GateRejected(GateReason.ROLLOUT_PAUSED)
        if row and (not source or source.mode == "off"):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return basis


def _text(payload: dict[str, JsonValue], input_id: UUID) -> str:
    messages = payload.get("messages")
    if set(payload) == {"messages"} and isinstance(messages, list) and len(messages) == 1:
        message = messages[0]
        if (
            isinstance(message, dict)
            and set(message) == {"id", "role", "content"}
            and message["role"] == "user"
            and message["id"] == str(input_id)
            and isinstance(text := message["content"], str)
            and text.strip()
            and "\x00" not in text
        ):
            return text
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)


async def _inspect(
    ctx: OrgContext, change: Change, basis: Basis, digests: ReceiptDigests, text: str
) -> CheckedChange:
    binding = basis.binding(change, ctx, digests)
    safe = text
    for policy in basis.policies:
        checked = await inspect_text(policy, text)
        safe = checked if safe == text else await inspect_text(policy, safe)
    redacted = safe != text
    if change.independent:
        from app.conversation_gate.web_work import instruction

        for policy in basis.policies:
            safe = await inspect_text(policy, safe, direction="egress")
        redacted = safe != text
        safe = instruction(safe)
        for policy in basis.policies:
            if await inspect_text(policy, safe) != safe:
                raise GateRejected(GateReason.POLICY_BLOCKED)
    if change.operation == "promote" and safe != text:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    steer = None
    if change.operation in ("apply", "steer"):
        if not change.run_id:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        steer = UserSteer(
            change.conversation_id,
            change.run_id,
            ctx,
            change.delivery_id,
            safe.strip(),
            change.queue_if_completed,
            True,
            change_binding=binding,
        )
        scope, body = inbox_gate_value(steer)
        value, proof = await admit(basis.current, scope, body)
        steer = replace(steer, text=str(value["text"]))
    else:
        if not change.input_id:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        scope = GateScope.from_context(
            ctx, change.conversation_id, "inbox", "chat", path="web_ingress"
        )
        value, proof = await admit_queue_change(
            basis.current,
            scope,
            binding,
            change.input_id,
            {"messages": [{"role": "user", "id": str(change.input_id), "content": safe}]},
        )
    return CheckedChange(
        change, basis, digests, proof, value, steer, redacted or proof.outcome == "redacted"
    )


@dataclass(frozen=True, slots=True)
class Replay:
    row: ConversationRunInput | None
    steer: ConversationRunSteer | None


async def _read_targets(
    db: AsyncSession, ctx: OrgContext, change: Change, *, lock: bool = False
) -> tuple[ConversationRunInput | None, ConversationRun | None]:
    row = run = None
    if change.run_id and change.operation != "promote":
        query = (
            select(ConversationRun)
            .where(
                ConversationRun.id == change.run_id,
                ConversationRun.conversation_id == change.conversation_id,
                steer_run_actor_scope(ctx),
            )
            .execution_options(populate_existing=True)
        )
        run = (
            await lock_query(db, LockClass.RUN, query.with_for_update())
            if lock
            else await db.scalar(query)
        )
        if not run:
            raise HTTPException(404, "Conversation not found")
    if change.input_id:
        stmt = (
            select(ConversationRunInput)
            .where(
                ConversationRunInput.id == change.input_id,
                ConversationRunInput.conversation_id == change.conversation_id,
                owned_input_predicate(ctx),
            )
            .execution_options(populate_existing=True)
        )
        row = (
            await lock_query(db, LockClass.INPUT, stmt.with_for_update())
            if lock
            else await db.scalar(stmt)
        )
        if not row:
            raise HTTPException(404, "Conversation not found")
    return row, run


async def _receipt(db: AsyncSession, ctx: OrgContext, change: Change) -> WebChangeReceipt | None:
    return await db.scalar(
        select(WebChangeReceipt).where(
            WebChangeReceipt.conversation_id == change.conversation_id,
            WebChangeReceipt.action_id == change.action_id,
            private_scope_predicate(WebChangeReceipt, ctx),
        )
    )


async def _enabled(db: AsyncSession, ctx: OrgContext, change: Change) -> None:
    if change.operation in ("steer", "apply") and (
        not settings.chat_steer_enabled
        or (await effective_setting(db, CHAT_STEER, ctx)).value is not True
    ):
        raise HTTPException(404, "Conversation not found")


async def _workers(db: AsyncSession) -> None:
    from contextlib import nullcontext

    from app.conversation_runs import site
    from app.services.conversation_run_queue_worker import _session_factory

    if db.get_bind().dialect.name == "sqlite":
        await site.require_gate_capable_workers(lambda: nullcontext(db))
        await db.rollback()
    else:
        await site.require_gate_capable_workers(_session_factory())


async def prepare_change(
    db: AsyncSession,
    ctx: OrgContext,
    change: Change,
    *,
    payload: dict[str, JsonValue] | None = None,
    text: str | None = None,
    extras: bool = False,
    lock_work: Callable[[], Awaitable[WorkAddress]] | None = None,
) -> CheckedChange | Replay | None:
    """No caller writes may precede the detached scan. Work callers own the commit."""
    from app.services.conversation_run_queue_mutations import (
        lock_owned_conversation,
        require_queue_executable,
    )
    from app.services.moldy_context import resolve_main_target

    cid = change.conversation_id
    if not change.work:
        await resolve_main_target(db, ctx, cid, change.main)
    if (change.work is None) != (lock_work is None):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    conversation = await require_private_conversation(db, cid, ctx)
    if change.work and (
        change.operation != "steer"
        or not change.run_id
        or change.queue_if_completed
        or change.input_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if change.independent != (conversation.source == INDEPENDENT_JOB_SOURCE):
        if change.work:
            raise conflict()
        return None
    if (
        not change.independent and conversation.source not in ("ui", "draft")
    ) or not conversation.agent_id:
        return None
    profile = await db.scalar(
        select(Agent.runtime_profile).where(Agent.id == conversation.agent_id)
    )
    if profile != "standard":
        return None
    with fresh_run_decision_scope():
        await require_agent_run(ctx, conversation.agent_id)
    row, run = await _read_targets(db, ctx, change)
    prior = await _receipt(db, ctx, change)
    current = await current_web_ingress_policy(db, ctx.tenant_id)
    source = admission_policy_for_input(row, ctx) if row else None
    target = admission_policy_for_run(run.metadata_json, ctx.tenant_id) if run else None
    protected = any(p and p.mode != "off" for p in (source, target, current))
    if not protected and not prior and not change.work and not change.main:
        return None
    await _enabled(db, ctx, change)
    scope = GateScope.from_context(
        ctx, cid, "inbox", "user_steer" if run else "chat", path="web_ingress"
    )
    try:
        if extras:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if row and change.operation == "queue_edit":
            if payload is None:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            text = _text(await public_queue_edit(db, ctx, row, payload), row.id)
        digests = receipt_digests(
            ctx.tenant_id,
            ag_ui_request_digest([change.identity(ctx), text]),
            prohibit_original=True,
        )
        checked = None
        if not prior:
            basis = await _basis(db, ctx, change, conversation, row, run)
            if row:
                if (
                    row.source != "chat"
                    or row.attachment_ids
                    or row.image_description_admission
                    or row.checkpoint_id
                ):
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                previous = _text(row.input_payload, row.id)
                if change.operation != "queue_edit":
                    text = previous
            if not text:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await db.rollback()
            await _workers(db)
            checked = await _inspect(ctx, change, basis, digests, text)
        else:
            await db.rollback()
        with fresh_run_decision_scope():
            if change.independent and change.work:
                from app.conversation_gate.web_work import lock_job_authority

                await lock_job_authority(db, ctx, cid, change.work.job_id)
            await require_queue_executable(db, cid, ctx)
            conversation = await lock_owned_conversation(db, conversation_id=cid, context=ctx)
            if not conversation.agent_id:
                raise HTTPException(404, "Conversation not found")
            await require_agent_run(ctx, conversation.agent_id)
            await _enabled(db, ctx, change)
        if change.main:
            await resolve_main_target(db, ctx, cid, change.main, lock=True)
        if change.work and change.independent:
            await lock_owned_conversation(
                db, conversation_id=change.work.parent_conversation_id, context=ctx
            )
        if lock_work and await lock_work() != change.work:
            raise conflict()
        row, run = await _read_targets(db, ctx, change, lock=True)
        existing = await _receipt(db, ctx, change)
        if existing:
            if digests.select(existing.digest_version)[1] != existing.request_digest:
                raise conflict()
            steer = None
            if existing.steer_id:
                steer = await db.scalar(
                    select(ConversationRunSteer).where(
                        ConversationRunSteer.id == existing.steer_id,
                        ConversationRunSteer.conversation_id == cid,
                        private_scope_predicate(ConversationRunSteer, ctx),
                    )
                )
                if not steer:
                    raise HTTPException(404, "Conversation not found")
            return Replay(row, steer)
        if not checked:
            raise conflict()
        await verify_locked(db, ctx, checked, conversation, row, run)
        return checked
    except GateRejected as exc:
        await db.rollback()
        await require_private_conversation(db, cid, ctx)
        await record_decision(db, scope, policy_version=current.version, reason=exc.reason)
        if not change.work:
            await db.commit()
        raise


async def verify_locked(
    db: AsyncSession,
    ctx: OrgContext,
    checked: CheckedChange,
    conversation: Conversation,
    row: ConversationRunInput | None,
    run: ConversationRun | None,
) -> None:
    change = checked.change
    if (
        conversation.id != change.conversation_id
        or (row.id if row else None) != change.input_id
        or (change.operation != "promote" and (run.id if run else None) != change.run_id)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if change.main and change.operation == "apply" and row and run:
        from app.services.moldy_access_run import require_transfer

        await require_transfer(db, ctx, row.id, run)
    live = await _basis(db, ctx, change, conversation, row, run)
    if live != checked.basis:
        raise GateRejected(GateReason.STALE_POLICY)
    await recheck_policy_dependencies(db, live.current)
    for policy in live.policies:
        await recheck_detector_version(db, policy, historical=True)
    checked.verify(ctx, change, checked.payload)


def save_receipt(
    db: AsyncSession,
    ctx: OrgContext,
    checked: CheckedChange,
    *,
    row: ConversationRunInput | None = None,
    steer: ConversationRunSteer | None = None,
) -> None:
    change = checked.change
    basis = checked.basis
    version, digest = checked.digests.select(None)
    if steer:
        steer.web_change_id = change.action_id
        value = steer_value(steer)
    elif row:
        row.web_change_id = change.action_id
        value = row.input_payload
    else:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    receipt = WebChangeReceipt(
        conversation_id=change.conversation_id,
        action_id=change.action_id,
        user_id=ctx.user_id,
        org_id=ctx.org_id,
        tenant_id=ctx.tenant_id,
        operation=change.operation,
        input_id=change.input_id,
        revision=row.revision if row else None,
        target_run_id=change.run_id,
        steer_id=steer.id if steer else None,
        request_digest=digest,
        digest_version=version,
        branch_digest=ag_ui_request_digest(basis.branch),
        source_version=basis.source.version if basis.source else None,
        target_version=basis.target.version if basis.target else None,
        policy_version=basis.current.version,
        detector_version=basis.current.detector_version,
        outcome="redacted" if checked.redacted else "allowed",
    )
    receipt.value_digest = delivery_digest(receipt, value)
    db.add(receipt)


def delivery_digest(receipt: WebChangeReceipt, value: object) -> str:
    if not receipt.digest_version.startswith("tenant-hmac-v1:"):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    signed = [
        str(receipt.tenant_id),
        str(receipt.org_id),
        str(receipt.user_id),
        str(receipt.conversation_id),
        str(receipt.action_id),
        receipt.operation,
        str(receipt.input_id),
        receipt.revision,
        str(receipt.target_run_id),
        str(receipt.steer_id),
        receipt.request_digest,
        receipt.branch_digest,
        receipt.source_version,
        receipt.target_version,
        receipt.policy_version,
        receipt.detector_version,
        receipt.outcome,
        value,
    ]
    return receipt_digests(
        receipt.tenant_id, ag_ui_request_digest(signed), prohibit_original=True
    ).select(receipt.digest_version)[1]


def steer_value(row: ConversationRunSteer) -> list[str]:
    return [
        row.source,
        str(row.sender_task_id),
        str(row.sender_conversation_id),
        str(row.sender_run_id),
        str(row.client_request_id),
        str(row.delivery_key),
        row.text,
    ]
