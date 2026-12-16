"""Resolve one real, requester-owned ask or connection prompt on its physical checkpoint."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.approvals import room_recording, service
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_scope import require_room_work_actor, room_context_for_question
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import is_private_egress_identifier
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_question_fields import room_question_runtime_enabled
from app.conversation_gate.room_text import room_text_commands_available
from app.conversation_gate.stream_text import checked_message_text
from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION, supports_room_controls
from app.exceptions import ConflictError
from app.guardrails.pinning import admission_policy_for_input, admission_policy_for_run
from app.marketplace.redaction import prepare_secret_values
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services.ag_ui_request_digest import ag_ui_request_digest, receipt_digests
from app.services.conversation_history_secrets import (
    HistorySecretSourceError,
    collect_strict_history_secrets,
)


def stale_answer() -> ConflictError:
    return ConflictError("ROOM_ANSWER_CHANGED", "질문이 변경되었거나 답변이 이미 처리되었습니다.")


async def answer_secrets(
    db: AsyncSession, agent_id: UUID, conversation_id: UUID
) -> tuple[str, ...]:
    try:
        secrets = await collect_strict_history_secrets(db, agent_id, conversation_id)
    except HistorySecretSourceError:
        raise GateRejected(GateReason.POLICY_BLOCKED) from None
    return prepare_secret_values(secrets)


@dataclass(frozen=True, slots=True)
class AnswerTarget:
    wait: RoomQuestionWait
    assignment: RoomAssignment
    request: RoomRequest
    period_id: UUID


@dataclass(frozen=True, slots=True)
class RoomAnswerSlot:
    token: str
    kind: Literal["text", "option", "options", "connection"]
    prompt: str | None = None
    options: tuple[tuple[int, str], ...] = ()
    attempt: int | None = None
    selection_range: tuple[int, int] | None = None
    custom_text: bool = True
    connection: dict[str, Any] | None = field(default=None, compare=False)
    """A connection prompt's requirement for the requester (public form)."""

    def accepts(self, kind: object) -> bool:
        return self.kind == kind or (
            self.custom_text and self.kind in ("option", "options") and kind == "text"
        )


@dataclass(frozen=True, slots=True)
class AnswerSource:
    target: AnswerTarget
    interrupt: service.PendingInterrupt = field(repr=False)
    policy: GatePolicy = field(repr=False)
    slot: RoomAnswerSlot = field(repr=False)


async def answer_target(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService | None,
    room_id: UUID,
    assignment_id: UUID,
    wait_id: UUID,
) -> AnswerTarget:
    w, a, r = RoomQuestionWait, RoomAssignment, RoomRequest
    row = (
        (
            await db.execute(
                select(w, a, r)
                .join(a, a.id == w.assignment_id)
                .join(r, r.id == w.request_id)
                .options(defer(w.answer_encrypted))
                .where(
                    *(cls.tenant_id == actor.tenant_id for cls in (w, a, r)),
                    *(cls.org_id == actor.org_id for cls in (w, a, r)),
                    *(cls.room_id == room_id for cls in (w, a, r)),
                    w.id == wait_id,
                    a.id == assignment_id,
                    w.target_user_id == actor.user_id,
                    r.requester_user_id == actor.user_id,
                    a.task_id == w.task_id,
                    a.request_id == r.id,
                )
                .execution_options(populate_existing=True)
            )
        )
        .tuples()
        .one_or_none()
    )
    if row is None:
        raise room_not_found()
    wait, assignment, request = row
    _, period, _ = await require_room_work_actor(
        db, actor, room_id, assignment.agent_id, retained=True, authz=authz
    )
    if period.id != request.member_period_id:
        raise room_not_found()
    return AnswerTarget(wait, assignment, request, period.id)


def _field_shape(
    kind: str, item: service.PendingInterrupt, token: str, requester: UUID | None = None
) -> RoomAnswerSlot:
    if kind == "connection":
        from app.approvals.room_native_connection import product_connection

        native = product_connection(item)
        return RoomAnswerSlot(
            token,
            "connection",
            attempt=native.attempt,
            connection=None if requester is None else _connection_of(native.payload, requester),
        )
    if kind != "question":
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    value = room_recording.product_question_value(item)
    if choices := value.get("options"):
        if "min_selections" in value and "max_selections" in value:
            return RoomAnswerSlot(
                token,
                "options",
                value["question"],
                tuple(enumerate(choices)),
                selection_range=(value["min_selections"], value["max_selections"]),
            )
        return RoomAnswerSlot(token, "option", value["question"], tuple(enumerate(choices)))
    return RoomAnswerSlot(token, "text", value["question"])


def _connection_of(payload: Mapping[str, Any], requester: UUID) -> dict[str, Any] | None:
    """The checked prompt's one item as the requester's requirement (a Room connection is
    always the requester's own). The Room row keeps no credential id: the requester
    answers in the Room and reconnects from their own connections."""
    from app.credentials import connection_requirements as requirements

    items = payload.get("items")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], Mapping):
        return None
    reason = payload.get("reason")
    internal = requirements.from_guard_item(
        items[0], requester_user_id=requester, reason=reason if isinstance(reason, str) else None
    )
    public = requirements.to_public(internal, viewer_user_id=requester, can_view_config=False)
    return {**public, "connect": {**public["connect"], "credential_id": None}}


async def answer_source(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService | None,
    room_id: UUID,
    assignment_id: UUID,
    wait_id: UUID,
) -> AnswerSource:
    target = await answer_target(db, actor, authz, room_id, assignment_id, wait_id)
    wait = target.wait
    if wait.status != "pending" or service.aware(wait.expires_at) <= service.now():
        raise stale_answer()
    context = await room_context_for_question(
        db, wait.id, actor=actor, stage="decision", authz=authz
    )
    run = await db.get_one(ConversationRun, wait.run_id)
    queued = await db.scalar(
        select(ConversationRunInput)
        .join(RoomAssignmentRun, RoomAssignmentRun.input_id == ConversationRunInput.id)
        .where(
            RoomAssignmentRun.assignment_id == assignment_id,
            RoomAssignmentRun.run_id == run.id,
            ConversationRunInput.run_id == run.id,
            ConversationRunInput.conversation_id == wait.conversation_id,
        )
    )
    policy = await read_room_publication_policy(db, actor.tenant_id)
    stamped = admission_policy_for_input(queued, actor) if queued is not None else None
    if (
        stamped is None
        or not supports_room_controls(context.control_version)
        or not room_question_runtime_enabled(stamped)
        or stamped != admission_policy_for_run(run.metadata_json, actor.tenant_id)
        or room_policy_semantic_digest(policy) != room_policy_semantic_digest(stamped)
        or not room_text_commands_available()
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    interrupts = await room_recording.room_checkpoint_interrupts(db, run, context)
    if (
        len(interrupts) != 1
        or interrupts[0].interrupt_id != wait.interrupt_id
        or room_recording.room_wait_kind(interrupts[0]) != wait.kind
    ):
        raise stale_answer()
    interrupt = interrupts[0]
    if wait.kind == "connection":
        from app.approvals.room_native_connection import require_product_connection

        await require_product_connection(db, context, run, interrupt, policy)
    canonical = ag_ui_request_digest(
        [
            "room.question.display.v1",
            str(room_id),
            str(actor.user_id),
            str(target.period_id),
            str(assignment_id),
            str(wait.id),
            str(run.id),
            room_policy_semantic_digest(policy),
            service.digest([interrupt.interrupt_id, list(interrupt.namespace), interrupt.payload]),
        ]
    )
    _, token = receipt_digests(actor.tenant_id, canonical, prohibit_original=True).select(None)
    slot = _field_shape(wait.kind, interrupt, token, actor.user_id)
    if context.control_version != ROOM_CONTROL_VERSION:
        if slot.kind == "options":
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if slot.kind == "option":
            slot = replace(slot, custom_text=False)
    return AnswerSource(target, interrupt, policy, slot)


async def read_room_answer_slot(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    wait_id: UUID,
    authz: AuthzService | None = None,
) -> RoomAnswerSlot:
    source = await answer_source(db, actor, authz, room_id, assignment_id, wait_id)
    slot = source.slot
    if slot.kind == "connection":
        return slot
    secrets = await answer_secrets(
        db, source.target.assignment.agent_id, source.target.wait.conversation_id
    )
    if slot.kind in ("option", "options"):
        from app.services.room_answer_options import check_option_display

        await check_option_display(slot, source.policy, secrets)
    else:
        if slot.prompt is None or is_private_egress_identifier(slot.prompt):
            raise GateRejected(GateReason.POLICY_BLOCKED)
        prompt = await checked_message_text(
            source.policy, slot.prompt, direction="egress", secrets=secrets
        )
        if not prompt.strip():
            raise GateRejected(GateReason.POLICY_BLOCKED)
        slot = RoomAnswerSlot(slot.token, "text", prompt)
    current = await answer_source(db, actor, authz, room_id, assignment_id, wait_id)
    if current.slot.token != slot.token:
        raise stale_answer()
    if (
        await answer_secrets(
            db, current.target.assignment.agent_id, current.target.wait.conversation_id
        )
        != secrets
    ):
        raise stale_answer()
    return slot
