"""Bind native pending inputs to the exact physical run of a private Room assignment."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

from langgraph.pregel._task_status import read_task_statuses
from langgraph.types import Interrupt
from sqlalchemy import Text, cast, func, literal, select, update
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.approvals import service
from app.approvals.room_native_connection import from_native_connection, require_product_connection
from app.approvals.room_native_news_approval import from_native_news_approval
from app.approvals.room_native_peer import RoomNativePeerWait, from_native_peer, peer_wait_reason
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_execution_preflight_current
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_question_fields import RoomQuestionValue, parse_room_question_args
from app.guardrails.pinning import admission_policy_for_run
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_wait import RoomQuestionWait
from app.services.ag_ui_pending_checkpoint import (
    _journal_namespaces,  # noqa: PLC2701
    _selected_head,  # noqa: PLC2701
    decode_pending_checkpoint,
)
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

type RoomWaitKind = Literal["approval", "question", "connection", "peer_approval", "peer_reply"]


def matches_room_run(run: ConversationRun, context: RoomExecutionContext) -> bool:
    return (
        context.access in ("execute", "decision")
        and run.run_source == "CHAT"
        and (run.id, run.conversation_id, run.agent_id, run.tenant_id, run.org_id, run.user_id)
        == (
            context.run_id,
            context.conversation_id,
            context.agent_id,
            context.tenant_id,
            context.org_id,
            context.user_id,
        )
    )


async def room_checkpoint_interrupts(
    db: AsyncSession, run: ConversationRun, room_context: RoomExecutionContext
) -> list[service.PendingInterrupt]:
    """Read only unanswered root cells still owned by this run, after its Room entry gate."""
    if not matches_room_run(run, room_context) or not room_execution_preflight_current(
        db, room_context
    ):
        return []
    return await _paused_cells(db, run, room_context)


async def room_resume_checkpoint_interrupts(
    db: AsyncSession,
    child: ConversationRun,
    parent: ConversationRun,
    context: RoomExecutionContext,
) -> list[service.PendingInterrupt]:
    """The admitted resume worker rechecks the one predecessor its stored receipt consumed."""
    from app.authz.room_execution_wait import check_resumed_room_intent

    if (
        context.access != "execute"
        or not matches_room_run(child, context)
        or not room_execution_preflight_current(db, context)
    ):
        return []
    assignment = await db.get(RoomAssignment, context.assignment_id)
    if assignment is None:
        return []
    await check_resumed_room_intent(db, child, parent, assignment)
    return await _paused_cells(db, parent, context)


async def _paused_cells(
    db: AsyncSession,
    run: ConversationRun,
    room_context: RoomExecutionContext,
) -> list[service.PendingInterrupt]:
    thread = str(run.conversation_id)
    coordinates = (
        await db.execute(
            select(
                Conversation.active_branch_checkpoint_id,
                ConversationRun.metadata_json["room_interrupts"],
            )
            .join(ConversationRun, ConversationRun.conversation_id == Conversation.id)
            .where(
                Conversation.id == run.conversation_id,
                Conversation.source == ROOM_SOURCE,
                Conversation.agent_id == room_context.agent_id,
                private_scope_predicate(Conversation, room_context),
                ConversationRun.id == run.id,
                ConversationRun.status == "interrupted",
                ConversationRun.interrupt_id.is_not(None),
                ConversationRun.cancel_requested_at.is_(None),
            )
        )
    ).one_or_none()
    if coordinates is None:
        return []
    selected, snapshot = coordinates
    saver = await conversation_checkpointer(thread, room_context, db=db)
    saved = await _selected_head(saver, thread, room_context.tenant_id, selected)
    if (
        saved is None
        or saved.metadata.get("moldy_run_id") != str(run.id)
        or saved.metadata.get(CHECKPOINT_TENANT_KEY) != str(room_context.tenant_id)
    ):
        return []
    try:
        pending = decode_pending_checkpoint(saved, room=True)
    except (TypeError, ValueError, AttributeError):
        return []
    if pending is None or run.interrupt_id not in pending.native_kinds:
        return []
    if snapshot is not None and (
        not isinstance(snapshot, dict)
        or set(snapshot) != set(pending.native_kinds)
        or not all(value is True for value in snapshot.values())
    ):
        return []
    namespaces = await _journal_namespaces(db, run.conversation_id, run.id, pending)
    if namespaces is None:
        return []
    # Normalized action_requests alone cannot prove that the graph called the
    # canonical Room ask tool. Retain the native field only for its actual task cell.
    cells = read_task_statuses(saved.pending_writes or ())
    result: list[service.PendingInterrupt] = []
    for item in pending.interrupts:
        ident = item["id"]
        task_id = pending.root_task_ids.get(ident, "")
        task = cells.get(task_id)
        origin = (
            next(
                (
                    cell
                    for cell in task.pending_interrupts
                    if type(cell) is Interrupt and cell.id == ident and cell.response_schema is None
                ),
                None,
            )
            if task
            and pending.native_kinds.get(ident)
            in ("ask_user", "auth_required", "approval", "room_peer_wait")
            else None
        )
        native = origin.value if origin is not None else None
        namespace = namespaces.get(ident, [])
        if pending.native_kinds.get(ident) == "room_peer_wait":
            peer = from_native_peer(ident, item["value"], namespace, native, task_id)
            if peer is not None:
                result.append(peer)
                continue
        if pending.native_kinds.get(ident) == "approval":
            news = from_native_news_approval(ident, item["value"], namespace, native, task_id)
            if news is not None:
                result.append(news)
                continue
        if isinstance(native, Mapping) and native.get("type") == "auth_required":
            policy = admission_policy_for_run(run.metadata_json, room_context.tenant_id)
            if policy is not None:
                connection = from_native_connection(
                    ident, item["value"], namespace, native, task_id=task_id, policy=policy
                )
                if connection is not None:
                    result.append(connection)
                    continue
        if isinstance(native, Mapping) and native.get("type") == "ask_user":
            try:
                fields = parse_room_question_args({k: v for k, v in native.items() if k != "type"})
            except GateRejected:
                pass
            else:
                result.append(
                    RoomNativeQuestion(
                        ident,
                        item["value"],
                        namespace,
                        fields["question"],
                        tuple(fields.get("options", [])),
                        fields.get("min_selections"),
                        fields.get("max_selections"),
                    )
                )
                continue
        result.append(service.PendingInterrupt(ident, item["value"], namespace))
    return result


@dataclass(frozen=True, slots=True)
class RoomNativeQuestion(service.PendingInterrupt):
    payload: Mapping[str, Any] = field(repr=False)
    question: str = field(default="", repr=False)
    options: tuple[str, ...] = field(default=(), repr=False)
    min_selections: int | None = None
    max_selections: int | None = None


def product_question_value(interrupt: service.PendingInterrupt) -> RoomQuestionValue:
    if not isinstance(interrupt, RoomNativeQuestion):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    args: dict[str, object] = {"question": interrupt.question, "options": list(interrupt.options)}
    if interrupt.min_selections is not None:
        args.update(
            mode="multi_select",
            min_selections=interrupt.min_selections,
            max_selections=interrupt.max_selections,
        )
    fields = parse_room_question_args(args)
    result: RoomQuestionValue = {"type": "ask_user", "question": fields["question"]}
    if options := fields.get("options"):
        result["options"] = options
    if "min_selections" in fields and "max_selections" in fields:
        result.update(
            mode="multi_select",
            min_selections=fields["min_selections"],
            max_selections=fields["max_selections"],
        )
    return result


def room_wait_kind(interrupt: service.PendingInterrupt) -> RoomWaitKind | None:
    """A native connection, a question, or a metadata-only tool decision."""
    if isinstance(interrupt, RoomNativeQuestion):
        return "question"
    payload = interrupt.payload
    reason = interrupt_fields(payload)["reason"]
    if reason == "moldy.auth_required":
        return "connection"
    if reason == "moldy.ask_user":
        return "question"
    if reason != "moldy.tool_approval":
        return None
    actions = payload.get("action_requests")
    if not isinstance(actions, list) or not actions:
        return None
    if all(isinstance(action, Mapping) and action.get("name") == "ask_user" for action in actions):
        return "question"
    allowed = service.room_action_display(payload)
    if allowed and all(action["allowed_decisions"] for action in allowed):
        return "approval"
    return None


async def record_room_wait(
    db: AsyncSession,
    run: ConversationRun,
    room_context: RoomExecutionContext,
    *,
    new_approvals: list[ApprovalRequest] | None = None,
) -> RoomWaitKind | None:
    """Within the locked transition, persist private cells; the observer parks the room turn."""
    if room_context.access != "execute":
        return None
    interrupts = await room_checkpoint_interrupts(db, run, room_context)
    if len(interrupts) == 1 and isinstance(cell := interrupts[0], RoomNativePeerWait):
        reason = await peer_wait_reason(db, room_context, cell)
        if reason is not None:
            marker = {"receipt": str(cell.receipt_id), "interrupt": cell.interrupt_id}
            current = await db.scalar(
                select(ConversationRun.metadata_json["room_peer_wait"]).where(
                    ConversationRun.id == run.id
                )
            )
            if current is not None and current != marker:
                return None
            await _stamp_run_member(db, run.id, "room_peer_wait", marker)
            await _stamp_run_member(db, run.id, "room_interrupts", {cell.interrupt_id: True})
            wait = await db.get(RoomQuestionWait, cell.receipt_id)
            if wait is None:
                db.add(
                    RoomQuestionWait(
                        id=cell.receipt_id,
                        tenant_id=room_context.tenant_id,
                        org_id=room_context.org_id,
                        room_id=room_context.room_id,
                        request_id=room_context.request_id,
                        task_id=room_context.task_id,
                        assignment_id=room_context.assignment_id,
                        conversation_id=run.conversation_id,
                        run_id=run.id,
                        interrupt_id=cell.interrupt_id,
                        target_user_id=room_context.user_id,
                        kind="peer_reply",
                        status="pending",
                        expires_at=service.now() + timedelta(minutes=settings.approval_ttl_minutes),
                    )
                )
                await db.flush()
            elif (wait.kind, wait.status, wait.run_id, wait.assignment_id, wait.interrupt_id) != (
                "peer_reply",
                "pending",
                run.id,
                room_context.assignment_id,
                cell.interrupt_id,
            ):
                raise GateRejected(GateReason.INVALID_ADMISSION)
            if reason == "peer_approval":
                from app.approvals.room_native_peer import peer_review_slot
                from app.models.room_peer_delegation import RoomPeerDelegation

                peer = await db.get_one(RoomPeerDelegation, cell.receipt_id)
                rows = await service.record_pending(
                    db,
                    run,
                    [peer_review_slot(peer, cell.interrupt_id)],
                    origin=service.RunOrigin(source=ROOM_SOURCE),
                    room_context=room_context,
                )
                if new_approvals is not None:
                    new_approvals.extend(rows)
        return reason
    kinds: dict[str, RoomWaitKind | None] = {
        item.interrupt_id: room_wait_kind(item) for item in interrupts
    }
    primary = kinds.get(run.interrupt_id or "")
    if primary is None or None in kinds.values():
        return None
    if "connection" in kinds.values():
        from app.approvals.room_product_tool_resume import product_wait_policy

        policy = await product_wait_policy(db, room_context, run.id)
        if policy is not None:
            if len(interrupts) != 1:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await require_product_connection(db, room_context, run, interrupts[0], policy)
    approvals = [item for item in interrupts if kinds[item.interrupt_id] == "approval"]
    if approvals:
        from app.approvals.room_product_tool_resume import check_recorded_tool_approval

        await check_recorded_tool_approval(db, room_context, run.id, interrupts)
    existing_approvals = {
        row.interrupt_id: row
        for row in await db.scalars(
            select(ApprovalRequest)
            .where(ApprovalRequest.run_id == run.id)
            .options(
                load_only(
                    ApprovalRequest.interrupt_id,
                    ApprovalRequest.status,
                    ApprovalRequest.source,
                    ApprovalRequest.room_assignment_id,
                    ApprovalRequest.args_digest,
                    ApprovalRequest.namespace,
                    raiseload=True,
                )
            )
        )
    }
    existing_waits = {
        row.interrupt_id: row
        for row in await db.scalars(
            select(RoomQuestionWait)
            .where(RoomQuestionWait.run_id == run.id)
            .options(
                load_only(
                    RoomQuestionWait.interrupt_id,
                    RoomQuestionWait.kind,
                    RoomQuestionWait.status,
                    RoomQuestionWait.assignment_id,
                    raiseload=True,
                )
            )
        )
    }
    for item in interrupts:
        ident = item.interrupt_id
        approval, wait = existing_approvals.get(ident), existing_waits.get(ident)
        if approval is not None and (
            kinds[ident] != "approval"
            or approval.status != "pending"
            or approval.source != ROOM_SOURCE
            or approval.room_assignment_id != room_context.assignment_id
            or approval.args_digest != service.args_digest(item.payload)
            or list(item.namespace) != approval.namespace
        ):
            return None
        if wait is not None and (
            kinds[ident] != wait.kind
            or wait.status != "pending"
            or wait.assignment_id != room_context.assignment_id
        ):
            return None
    # Retain only the slot identifiers, so a reader can authenticate siblings of the
    # run's primary interrupt without opening the checkpointer or exposing its cells.
    await _stamp_run_member(db, run.id, "room_interrupts", dict.fromkeys(sorted(kinds), True))
    if approvals:
        rows = await service.record_pending(
            db,
            run,
            approvals,
            origin=service.RunOrigin(source=ROOM_SOURCE),
            room_context=room_context,
        )
        if new_approvals is not None:
            new_approvals.extend(rows)
    for item in interrupts:
        kind = kinds[item.interrupt_id]
        if kind == "approval" or item.interrupt_id in existing_waits:
            continue
        db.add(
            RoomQuestionWait(
                tenant_id=room_context.tenant_id,
                org_id=room_context.org_id,
                room_id=room_context.room_id,
                request_id=room_context.request_id,
                task_id=room_context.task_id,
                assignment_id=room_context.assignment_id,
                conversation_id=run.conversation_id,
                run_id=run.id,
                interrupt_id=item.interrupt_id,
                target_user_id=room_context.user_id,
                kind=kind,
                status="pending",
                expires_at=service.now() + timedelta(minutes=settings.approval_ttl_minutes),
            )
        )
    await db.flush()
    return primary


async def _stamp_run_member(
    db: AsyncSession,
    run_id: UUID,
    key: Literal["room_interrupts", "room_peer_wait"],
    value: Mapping[str, str | bool],
) -> None:
    """Merge one safe JSON member without hydrating the run's private command metadata."""
    values = json.dumps(value)
    column = ConversationRun.metadata_json
    if db.get_bind().dialect.name == "postgresql":
        base = func.coalesce(
            func.nullif(cast(column, JSONB), cast(literal("null"), JSONB)),
            cast(literal("{}"), JSONB),
        )
        stamped = func.jsonb_set(
            base, literal([key], type_=ARRAY(Text)), cast(literal(values), JSONB)
        )
    else:
        base = func.coalesce(func.nullif(column, "null"), "{}")
        stamped = func.json_set(base, f"$.{key}", func.json(values))
    await db.execute(
        update(ConversationRun)
        .where(ConversationRun.id == run_id, column[key].as_string().is_(None))
        .values(metadata_json=stamped)
        .execution_options(synchronize_session=False)
    )


async def record_parked_room_run(
    db: AsyncSession, run_id: UUID, context: OrgContext
) -> list[ApprovalRequest]:
    """Reconcile a committed parked assignment; an old terminal hook cannot create a new wait."""
    from app.approvals.recording import notify_requested
    from app.authz.room_execution_scope import room_context_for_run
    from app.exceptions import AppError

    try:
        room_context = await room_context_for_run(db, run_id, actor=context)
        await acquire_execution_proof(db, room_context)
    except AppError as exc:
        if exc.status in (403, 404, 409):
            return []
        raise
    assignment = await db.get(RoomAssignment, room_context.assignment_id)
    run = await db.get(ConversationRun, run_id)
    if run is None or assignment is None or assignment.status != "waiting":
        return []
    expected = (
        assignment.hold_reason if assignment.wait_reason == "held" else assignment.wait_reason
    )
    if expected not in ("approval", "question", "connection", "peer_approval", "peer_reply"):
        return []
    new_approvals: list[ApprovalRequest] = []
    reason = await record_room_wait(db, run, room_context, new_approvals=new_approvals)
    if reason is None or reason != expected:
        await db.rollback()
        return []
    await notify_requested(db, new_approvals)
    await db.commit()
    return new_approvals
