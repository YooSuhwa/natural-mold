"""Approval requests: record, decide once, expire (feature plan v2 순번 13, 17.2).

A run that stops for a person's approval (a HITL interrupt with ``action_requests``) gets
one ``ApprovalRequest`` row per interrupt (``record_pending``). Whoever decides first, in
the chat's approval card or in the approval inbox, moves the row away from ``pending``
with a compare-and-set (``claim``) inside the transaction that queues the resumed run;
everyone after that gets ``ApprovalStale``. A row past ``expires_at`` can no longer be
approved; ``expire`` ends it as ``expired`` (the inbox module then resumes the run with a
rejection so the agent finishes its turn).

``ask_user`` questions and connection prompts are not approvals and get no row.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload, load_only

from app.agent_runtime.memory_paths import origin_run_path, unsupported_run_source
from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD, redact_protocol_data
from app.approvals import grants
from app.approvals.independent_visibility import chat_approval_source
from app.approvals.recorded_interrupts import recorded_approval_displays
from app.approvals.room_display import room_action_metadata
from app.authz import registration
from app.authz.audit_actions import (
    APPROVAL_DECIDED,
    APPROVAL_EXPIRED,
    APPROVAL_REQUESTED,
)
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_locks import lock_query
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.exceptions import AppError
from app.models.approval_request import APPROVAL_SOURCES, ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.services import audit_service
from app.tool_gateway.names import registered_review

if TYPE_CHECKING:
    from app.authz.room_execution_context import RoomExecutionContext

_TOOL_SOURCES: Final = frozenset(APPROVAL_SOURCES).difference(("registration", "skill_intake"))
_NOT_APPROVALS: Final = frozenset({"ask_user"})
_REASONS: Final = {"expiry": "approval_expired", "emergency_stop": "emergency_stop"}


class ApprovalStale(Exception):
    """The request was already decided, expired or no longer matches the run."""

    def __init__(self, status: str) -> None:
        super().__init__(f"approval request is {status}")
        self.status = status


def now() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def digest(value: Any) -> str:
    """A stable hash of tool arguments (the decider never sees more than this of them)."""
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def approval_actions(payload: Any) -> list[Mapping[str, Any]] | None:
    """The approval actions of an interrupt payload; ``None`` for questions and prompts."""
    if not isinstance(payload, Mapping):
        return None
    requests = payload.get("action_requests")
    if not isinstance(requests, list) or not requests:
        return None
    actions = [item for item in requests if isinstance(item, Mapping)]
    if len(actions) != len(requests):
        return None
    if all(action.get("name") in _NOT_APPROVALS for action in actions):
        return None
    return actions


def _allowed(payload: Mapping[str, Any], index: int, name: Any) -> list[str]:
    configs = payload.get("review_configs")
    if not isinstance(configs, list):
        return []
    picked: Any = configs[index] if index < len(configs) else None
    if not isinstance(picked, Mapping) or picked.get("action_name") not in (None, name):
        picked = next(
            (c for c in configs if isinstance(c, Mapping) and c.get("action_name") == name), None
        )
    decisions = picked.get("allowed_decisions") if isinstance(picked, Mapping) else None
    return [str(d) for d in decisions] if isinstance(decisions, list) else []


def _view(payload: Mapping[str, Any], secret_values: Iterable[str] | None) -> list[dict[str, Any]]:
    """The actions as the decider sees them: names, masked arguments, allowed decisions."""
    actions = approval_actions(payload) or []
    if secret_values is None:
        return [
            {
                "name": REDACTED_SENSITIVE_FIELD,
                "args": REDACTED_SENSITIVE_FIELD,
                "description": None,
                "allowed_decisions": [
                    d for d in _allowed(payload, index, action.get("name")) if d == "reject"
                ],
            }
            for index, action in enumerate(actions)
        ]
    configs = payload.get("review_configs")
    masked = redact_protocol_data(
        "input",
        [dict(action) for action in actions],
        redact_memory=False,
        secret_values=list(secret_values),
    )
    return [
        {
            "name": str(shown.get("name") or "") if isinstance(shown, Mapping) else "",
            "args": shown.get("args") if isinstance(shown, Mapping) else None,
            "description": (str(shown.get("description") or "")[:2000] or None)
            if isinstance(shown, Mapping)
            else None,
            "allowed_decisions": _allowed(payload, index, action.get("name")),
            **(
                {"registered_tool": True}
                if isinstance(configs, list)
                and index < len(configs)
                and isinstance(shown, Mapping)
                and registered_review(configs[index], shown.get("name"))
                else {}
            ),
            **{
                key: shown[key]
                for key in ("tool_label", "account_label", "destination", "approval_reason")
                if isinstance(shown, Mapping) and isinstance(shown.get(key), str)
            },
            **(
                {
                    "args": {},
                    "cost_required": True,
                    "cost_preview": {**shown["cost_preview"], "action_index": index}
                    if isinstance(shown.get("cost_preview"), dict)
                    else None,
                }
                if isinstance(shown, Mapping)
                and shown.get("name") == "execute_in_skill"
                and (shown.get("cost_required") or isinstance(shown.get("cost_preview"), dict))
                else {}
            ),
        }
        for index, (action, shown) in enumerate(zip(actions, masked, strict=True))
    ]


def args_digest(payload: Mapping[str, Any]) -> str:
    actions = approval_actions(payload) or []
    return digest([[a.get("name"), a.get("args")] for a in actions])


def room_action_display(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The metadata-only Room inbox accepts parameterless decisions for this checkpoint."""
    return [
        room_action_metadata(_allowed(payload, i, action.get("name")))
        for i, action in enumerate(approval_actions(payload) or [])
    ]


@dataclass(frozen=True, slots=True)
class PendingInterrupt:
    interrupt_id: str
    payload: Mapping[str, Any]
    namespace: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class RunOrigin:
    """What the run is for: where it came from and which schedule or API run waits on it."""

    agent_name: str = ""
    source: str | None = None
    trigger_id: uuid.UUID | None = None
    trigger_run_id: uuid.UUID | None = None
    api_run_id: uuid.UUID | None = None
    workflow_run_id: uuid.UUID | None = None
    workflow_step_run_id: uuid.UUID | None = None


async def _inherited(
    db: AsyncSession, run: ConversationRun, source: str, room_assignment_id: uuid.UUID | None
) -> ApprovalRequest | None:
    """Every approval claimed by a resume must agree with the verified execution source."""
    query = select(ApprovalRequest).where(ApprovalRequest.resumed_run_id == run.id)
    if room_assignment_id is not None:
        query = query.options(
            load_only(
                ApprovalRequest.source,
                ApprovalRequest.conversation_id,
                ApprovalRequest.org_id,
                ApprovalRequest.tenant_id,
                ApprovalRequest.subject_user_id,
                ApprovalRequest.room_assignment_id,
                ApprovalRequest.trigger_id,
                ApprovalRequest.trigger_run_id,
                ApprovalRequest.api_run_id,
                ApprovalRequest.workflow_run_id,
                ApprovalRequest.workflow_step_run_id,
                raiseload=True,
            )
        )
    rows = list(await db.scalars(query))
    for row in rows:
        if (
            row.source,
            row.conversation_id,
            row.org_id,
            row.tenant_id,
            row.subject_user_id,
            row.room_assignment_id,
        ) != (
            source,
            run.conversation_id,
            run.org_id,
            run.tenant_id,
            run.user_id,
            room_assignment_id,
        ):
            raise unsupported_run_source()
    return rows[0] if rows else None


async def _tool_source(
    db: AsyncSession, run: ConversationRun, room_context: RoomExecutionContext | None
) -> str:
    path = await origin_run_path(db, run)
    if path not in _TOOL_SOURCES:
        raise unsupported_run_source()
    if path == "chat":
        source = await chat_approval_source(db, run, room_context=room_context)
    else:
        if room_context is not None or await db.scalar(
            select(Conversation.id).where(
                Conversation.id == run.conversation_id, Conversation.source == ROOM_SOURCE
            )
        ):
            raise unsupported_run_source()
        source = path
    return source


def matches_interrupt(row: ApprovalRequest, interrupt: PendingInterrupt) -> bool:
    return (
        row.interrupt_id == interrupt.interrupt_id
        and approval_actions(interrupt.payload) is not None
        and args_digest(interrupt.payload) == row.args_digest
        and (not interrupt.namespace or tuple(interrupt.namespace) == tuple(row.namespace or ()))
    )


async def carry_pending(
    db: AsyncSession,
    run: ConversationRun,
    interrupts: Iterable[PendingInterrupt],
    *,
    source: str | None = None,
) -> list[ApprovalRequest]:
    """Rebind only the direct parent's still-waiting approvals under the conversation lock."""
    if run.parent_run_id is None or run.source != "resume" or run.status != "interrupted":
        return []
    pending = {item.interrupt_id: item for item in interrupts}
    if not pending:
        return []
    if source is None:
        source = await _tool_source(db, run, None)
    recorded = select(ApprovalRequest.interrupt_id).where(ApprovalRequest.run_id == run.id)
    rows = await db.scalars(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.run_id == run.parent_run_id,
            ApprovalRequest.conversation_id == run.conversation_id,
            ApprovalRequest.tenant_id == run.tenant_id,
            ApprovalRequest.org_id == run.org_id,
            ApprovalRequest.subject_user_id == run.user_id,
            ApprovalRequest.decider_user_id == run.user_id,
            ApprovalRequest.source == source,
            ApprovalRequest.kind == "tool",
            ApprovalRequest.room_assignment_id.is_(None),
            ApprovalRequest.status == "pending",
            ApprovalRequest.interrupt_id.in_(pending.keys()),
            ApprovalRequest.interrupt_id.not_in(recorded),
        )
        .order_by(ApprovalRequest.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    moved = []
    for row in rows:
        if matches_interrupt(row, pending[row.interrupt_id]):
            await grants.carry(db, row, run.id)
            row.run_id = run.id
            moved.append(row)
    if moved:
        await db.flush()
    return moved


async def record_pending(
    db: AsyncSession,
    run: ConversationRun,
    interrupts: Iterable[PendingInterrupt],
    *,
    origin: RunOrigin,
    secret_values: Iterable[str] | None = (),
    room_context: RoomExecutionContext | None = None,
    carry: bool = False,
    siblings: Iterable[PendingInterrupt] = (),
) -> list[ApprovalRequest]:
    """One pending row per approval interrupt of ``run`` (idempotent per interrupt)."""
    if run.tenant_id is None:
        return []
    query = select(ConversationRun).where(ConversationRun.id == run.id).with_for_update()
    if room_context is not None:
        query = query.where(
            ConversationRun.conversation_id == room_context.conversation_id,
            private_scope_predicate(ConversationRun, room_context),
            ConversationRun.status == "interrupted",
        ).options(
            lazyload("*"),
            load_only(
                ConversationRun.id,
                ConversationRun.tenant_id,
                ConversationRun.org_id,
                ConversationRun.user_id,
                ConversationRun.agent_id,
                ConversationRun.conversation_id,
                ConversationRun.parent_run_id,
                ConversationRun.source,
                ConversationRun.run_source,
                ConversationRun.runtime_policy_version,
                ConversationRun.runtime_policy_hash,
                raiseload=True,
            ),
        )
    locked_run = await lock_query(db, LockClass.RUN, query)
    if locked_run is None:
        return []
    run = locked_run
    secrets = list(secret_values) if secret_values is not None else None
    source = await _tool_source(db, run, room_context)
    if origin.source is not None and origin.source != source:
        raise unsupported_run_source()
    assignment_id = room_context.assignment_id if room_context is not None else None
    parent = (
        await _inherited(db, run, source, assignment_id) if run.parent_run_id is not None else None
    )
    displays = (
        await recorded_approval_displays(db, run)
        if secrets is None and room_context is None
        else {}
    )
    trigger_id = origin.trigger_id or (parent.trigger_id if parent else None)
    trigger_run_id = origin.trigger_run_id or (parent.trigger_run_id if parent else None)
    api_run_id = origin.api_run_id or (parent.api_run_id if parent else None)
    workflow_run_id = origin.workflow_run_id or (parent.workflow_run_id if parent else None)
    workflow_step_run_id = origin.workflow_step_run_id or (
        parent.workflow_step_run_id if parent else None
    )
    if carry and room_context is None and run.parent_run_id is not None:
        interrupts = tuple(interrupts)
        await carry_pending(db, run, (*interrupts, *siblings), source=source)
    created: list[ApprovalRequest] = []
    for interrupt in interrupts:
        if approval_actions(interrupt.payload) is None:
            continue
        exists = await db.scalar(
            select(ApprovalRequest.id).where(
                ApprovalRequest.run_id == run.id,
                ApprovalRequest.interrupt_id == interrupt.interrupt_id,
            )
        )
        if exists is not None:
            continue
        hashed = args_digest(interrupt.payload)
        attempts = (
            select(func.count())
            .select_from(ApprovalRequest)
            .where(
                ApprovalRequest.conversation_id == run.conversation_id,
                ApprovalRequest.args_digest == hashed,
            )
        )
        if room_context is not None:
            attempts = attempts.where(ApprovalRequest.room_assignment_id == assignment_id)
        earlier = await db.scalar(attempts)
        display = displays.get(interrupt.interrupt_id)
        if room_context is not None:
            actions = room_action_display(interrupt.payload)
        elif (
            display is not None
            and args_digest(display) == hashed
            and display.get("review_configs") == interrupt.payload.get("review_configs")
        ):
            actions = _view(display, ())
        else:
            actions = _view(interrupt.payload, secrets)
        row = ApprovalRequest(
            tenant_id=run.tenant_id,
            org_id=run.org_id,
            conversation_id=run.conversation_id,
            run_id=run.id,
            interrupt_id=interrupt.interrupt_id,
            namespace=list(interrupt.namespace),
            agent_id=run.agent_id,
            agent_name=origin.agent_name[:200],
            source=source,
            room_assignment_id=assignment_id,
            trigger_id=trigger_id,
            trigger_run_id=trigger_run_id,
            api_run_id=api_run_id,
            workflow_run_id=workflow_run_id,
            workflow_step_run_id=workflow_step_run_id,
            subject_user_id=run.user_id,
            requester_user_id=(
                room_context.user_id
                if room_context is not None
                else run.on_behalf_of_user_id or run.user_id
            ),
            decider_user_id=run.user_id,
            actions=actions,
            args_digest=hashed,
            attempt=int(earlier or 0) + 1,
            policy_version=run.runtime_policy_version,
            policy_hash=run.runtime_policy_hash,
            status="pending",
            decision_no=0,
            expires_at=now() + timedelta(minutes=settings.approval_ttl_minutes),
        )
        db.add(row)
        created.append(row)
        await db.flush()
        await grants.issue(db, row, interrupt.payload)
        if (
            room_context is None
            and run.execution_contract_version
            and (run.metadata_json or {}).get("skill_policy_mode") == "enforce"
        ):
            from app.skills.execution.skill_approval import link_actions

            await db.flush()
            await link_actions(db, row, interrupt.payload)
    if not created:
        return []
    await db.flush()
    for row in created:
        await _audit(db, row, APPROVAL_REQUESTED, outcome="success", actor_type="system")
    return created


def _status_for(decisions: Sequence[str]) -> str:
    if decisions and all(decision == "reject" for decision in decisions):
        return "rejected"
    if any(decision == "edit" for decision in decisions):
        return "edited"
    return "approved"


@dataclass(frozen=True, slots=True)
class Claim:
    """One decision: which interrupts of which run, by whom, through which channel."""

    run_id: uuid.UUID
    decisions: Mapping[str, Sequence[str]]
    channel: str
    actor_id: uuid.UUID | None
    resumed_run_id: uuid.UUID | None = None
    edited_digests: Mapping[str, str] | None = None
    reason: str | None = None
    responses: Mapping[str, Any] | None = None
    checkpoints: Mapping[str, Mapping[str, Any]] | None = None


async def claim(db: AsyncSession, request: Claim) -> list[ApprovalRequest]:
    """Move each named pending row to its decision exactly once (compare-and-set).

    Raises ``ApprovalStale`` when a row was already decided or has expired; the caller's
    transaction (which also holds the resumed run) must then roll back. Interrupts with no
    row (questions, runs from before this table) pass through.
    """
    rows = list(
        (
            await db.execute(
                select(ApprovalRequest).where(
                    ApprovalRequest.run_id == request.run_id,
                    ApprovalRequest.interrupt_id.in_(list(request.decisions)),
                )
            )
        ).scalars()
    )
    stamp = now()
    expiry = request.channel in {"expiry", "emergency_stop"}
    for row in rows:
        decisions = list(request.decisions[row.interrupt_id])
        status = (
            "expired"
            if request.channel == "expiry"
            else "canceled"
            if request.channel == "emergency_stop"
            else _status_for(decisions)
        )
        guard = [ApprovalRequest.id == row.id, ApprovalRequest.status == "pending"]
        if not expiry:
            await grants.recheck_decider(db, row, request.actor_id)
            guard.append(ApprovalRequest.expires_at > stamp)
        result = await db.execute(
            update(ApprovalRequest)
            .where(*guard)
            .values(
                status=status,
                channel=request.channel,
                decided_by=request.actor_id,
                decided_at=stamp,
                decisions=decisions,
                decision_no=ApprovalRequest.decision_no + 1,
                resumed_run_id=request.resumed_run_id,
                edited_args_digest=(request.edited_digests or {}).get(row.interrupt_id),
                reason=request.reason or _REASONS.get(request.channel),
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            await db.refresh(row)
            current = row.status
            if current == "pending" and aware(row.expires_at) <= stamp:
                current = "expired"
            raise ApprovalStale(current)
        await db.refresh(row)
        await grants.decide(
            db,
            row,
            (request.responses or {}).get(row.interrupt_id),
            (request.checkpoints or {}).get(row.interrupt_id),
        )
        if row.source == "chat" and row.org_id:
            from app.skills.execution.skill_approval import decide_actions

            await decide_actions(db, row)
        action = APPROVAL_EXPIRED if status == "expired" else APPROVAL_DECIDED
        await _audit(
            db,
            row,
            action,
            outcome="denied" if status in {"rejected", "expired", "canceled"} else "success",
            actor_type="user" if request.actor_id else "system",
        )
    return rows


async def audit_requested(db: AsyncSession, row: ApprovalRequest) -> None:
    """The request's creation audit, for rows recorded outside ``record_pending``."""
    await _audit(db, row, APPROVAL_REQUESTED, outcome="success", actor_type="system")


async def claim_business(
    db: AsyncSession,
    row: ApprovalRequest,
    *,
    decision: str,
    channel: str,
    actor_id: uuid.UUID | None,
) -> ApprovalRequest:
    """``claim`` for a workflow approval node (no run to resume): one compare-and-set."""
    stamp = now()
    expiry = channel == "expiry"
    status = "expired" if expiry else _status_for([decision])
    guard = [ApprovalRequest.id == row.id, ApprovalRequest.status == "pending"]
    if not expiry:
        guard.append(ApprovalRequest.expires_at > stamp)
    result = await db.execute(
        update(ApprovalRequest)
        .where(*guard)
        .values(
            status=status,
            channel=channel,
            decided_by=actor_id,
            decided_at=stamp,
            decisions=[decision],
            decision_no=ApprovalRequest.decision_no + 1,
            reason=_REASONS.get(channel),
        )
        .execution_options(synchronize_session=False)
    )
    await db.refresh(row)
    if result.rowcount != 1:  # type: ignore[attr-defined]
        current = row.status
        if current == "pending" and aware(row.expires_at) <= stamp:
            current = "expired"
        raise ApprovalStale(current)
    action = APPROVAL_EXPIRED if status == "expired" else APPROVAL_DECIDED
    await _audit(
        db,
        row,
        action,
        outcome="denied" if status in {"rejected", "expired"} else "success",
        actor_type="user" if actor_id else "system",
    )
    return row


async def due_for_expiry(
    db: AsyncSession,
    *,
    limit: int = 100,
    after: tuple[datetime, uuid.UUID] | None = None,
    through: datetime | None = None,
) -> list[ApprovalRequest]:
    query = select(ApprovalRequest).where(
        ApprovalRequest.status == "pending", ApprovalRequest.expires_at <= (through or now())
    )
    return await _due_page(db, query, limit, after)


async def due_for_notice(
    db: AsyncSession,
    *,
    limit: int = 100,
    after: tuple[datetime, uuid.UUID] | None = None,
) -> list[ApprovalRequest]:
    stamp = now()
    query = select(ApprovalRequest).where(
        ApprovalRequest.status == "pending",
        ApprovalRequest.expires_at > stamp,
        ApprovalRequest.expires_at
        <= stamp + timedelta(minutes=settings.approval_expiring_notice_minutes),
        ApprovalRequest.expiring_notified_at.is_(None),
    )
    return await _due_page(db, query, limit, after)


async def _due_page(
    db: AsyncSession,
    query: Select[tuple[ApprovalRequest]],
    limit: int,
    after: tuple[datetime, uuid.UUID] | None,
) -> list[ApprovalRequest]:
    if after is not None:
        deadline, ident = after
        query = query.where(
            or_(
                ApprovalRequest.expires_at > deadline,
                and_(ApprovalRequest.expires_at == deadline, ApprovalRequest.id > ident),
            )
        )
    return list(
        await db.scalars(
            query.order_by(ApprovalRequest.expires_at, ApprovalRequest.id).limit(limit)
        )
    )


async def pending_for_run(db: AsyncSession, run_id: uuid.UUID) -> list[ApprovalRequest]:
    return list(
        (
            await db.execute(
                select(ApprovalRequest).where(
                    ApprovalRequest.run_id == run_id, ApprovalRequest.status == "pending"
                )
            )
        ).scalars()
    )


async def _mine(
    db: AsyncSession, context: OrgContext, *, pending: bool, include_rooms: bool = True
) -> ColumnElement[bool]:
    """The caller's requests to decide in the current organization (or the company's).

    A registration request has no one decider (tool-governance-plan G9): company
    administrators see the company's, an organization's administrators see theirs.
    """
    from app.approvals.independent_visibility import readable_approval

    personal = await readable_approval(db, context)
    own = and_(
        personal,
        ApprovalRequest.kind.notin_(("registration", "skill_intake_review")),
        ApprovalRequest.decider_user_id == context.user_id,
        or_(ApprovalRequest.org_id == context.org_id, ApprovalRequest.org_id.is_(None)),
    )
    if include_rooms:
        from app.approvals.room_visibility import authorized_room_approval_ids

        try:
            confirmed = await authorized_room_approval_ids(db, context, pending=pending)
        except AppError as error:
            if error.status < 500:
                raise
            confirmed = set()
        if confirmed:
            own = or_(own, ApprovalRequest.id.in_(confirmed))
    scope = await registration.decider_scope(db, context)
    if scope is None:
        return own
    registrations = and_(
        personal,
        ApprovalRequest.kind == "registration",
        ApprovalRequest.tenant_id == context.tenant_id,
    )
    if scope == "organization":
        registrations = and_(registrations, ApprovalRequest.org_id == context.org_id)
    reviews = and_(
        ApprovalRequest.kind == "skill_intake_review",
        ApprovalRequest.tenant_id == context.tenant_id,
        ApprovalRequest.org_id == context.org_id,
        ApprovalRequest.subject_user_id != context.user_id,
    )
    return or_(own, registrations, reviews)


def _of_parent(context: OrgContext, parent_conversation_id: uuid.UUID) -> ColumnElement[bool]:
    """Requests of the background tasks one of the caller's conversations started."""
    return ApprovalRequest.conversation_id.in_(
        select(IndependentChatJob.child_conversation_id).where(
            private_scope_predicate(IndependentChatJob, context),
            IndependentChatJob.parent_conversation_id == parent_conversation_id,
            IndependentChatJob.cancel_requested_at.is_(None),
        )
    )


async def list_for_decider(
    db: AsyncSession,
    context: OrgContext,
    *,
    pending: bool,
    limit: int,
    parent_conversation_id: uuid.UUID | None = None,
) -> list[ApprovalRequest]:
    """The caller's requests; with a parent conversation, only its tasks' requests.

    The same rows, read rules and decision path as the whole inbox: a conversation that
    is not the caller's, or has no such task, lists nothing.
    """
    query = select(ApprovalRequest).where(
        await _mine(db, context, pending=pending, include_rooms=parent_conversation_id is None)
    )
    if parent_conversation_id is not None:
        query = query.where(_of_parent(context, parent_conversation_id))
    if pending:
        query = query.where(ApprovalRequest.status == "pending").order_by(
            ApprovalRequest.expires_at
        )
    else:
        query = query.where(ApprovalRequest.status != "pending").order_by(
            ApprovalRequest.decided_at.desc().nulls_last(), ApprovalRequest.created_at.desc()
        )
    return list((await db.execute(query.limit(limit))).scalars())


async def pending_count(db: AsyncSession, context: OrgContext) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(ApprovalRequest)
        .where(await _mine(db, context, pending=True), ApprovalRequest.status == "pending")
    )
    return int(count or 0)


async def _audit(
    db: AsyncSession, row: ApprovalRequest, action: str, *, outcome: str, actor_type: str
) -> None:
    from app.observability.otlp import trace_id_of

    metadata = {
        "source": row.source,
        "status": row.status,
        "channel": row.channel,
        "decision_no": row.decision_no,
    }
    run_id = None
    name = None
    if row.room_assignment_id is None and row.source != ROOM_SOURCE:
        run_id = row.run_id
        names = (a.get("tool_label") or a.get("name", "") for a in row.actions)
        name = ", ".join(names)[:200] or None
        metadata.update(
            attempt=row.attempt,
            interrupt_id=row.interrupt_id,
            args_digest=row.args_digest,
            decider_user_id=str(row.decider_user_id),
            decided_by=str(row.decided_by) if row.decided_by else None,
            decisions=list(row.decisions or []),
            tools=[
                {key: a[key] for key in ("name", "tool_label", "destination") if a.get(key)}
                for a in row.actions
            ],
        )
    await audit_service.record_event(
        db,
        actor_type=actor_type,
        actor_user_id=row.decided_by if action != APPROVAL_REQUESTED else None,
        action=action,
        target_type="approval_request",
        target_id=row.id,
        target_name_snapshot=name,
        target_owner_user_id=row.subject_user_id,
        owner_user_id=row.subject_user_id,
        outcome=outcome,
        reason_code=row.reason if action != APPROVAL_REQUESTED else None,
        run_id=run_id,
        trace_id=trace_id_of(str(run_id)) if run_id else None,
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        metadata=metadata,
    )


__all__ = [
    "ApprovalStale",
    "Claim",
    "PendingInterrupt",
    "RunOrigin",
    "approval_actions",
    "args_digest",
    "claim",
    "digest",
    "due_for_expiry",
    "due_for_notice",
    "list_for_decider",
    "pending_count",
    "pending_for_run",
    "record_pending",
]
