"""Requester consent and idempotent control of one room task. Callers own the transaction."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.room_access import authorize_room, room_not_found
from app.authz.room_execution_scope import require_room_work_actor
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import check_deferred_room_message, check_room_retry_input
from app.database import ORG_INFO_KEY, SCOPE_INFO_KEY
from app.exceptions import AppError, ConflictError, ValidationError
from app.feature_settings import PROJECTS_ROOMS, effective_setting
from app.models.room_journal import RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage
from app.models.room_work_command import RoomWorkCommand
from app.schemas.room_handoff import RoomHandoff
from app.services.room_work import rotate_attempt
from app.services.room_work_budget import (
    DISPATCH_WAIT_BUDGET_REASONS,
    RoomBudgetExceeded,
    check_assignment_budget,
)
from app.services.room_work_command_scope import (
    TERMINAL,
    WorkScope,
    active_period,
    command_scope,
    room_version_retry_eligible,
    stale,
)
from app.services.room_work_consent import consent_terms
from app.services.room_work_stop import stop_assignment

type Operation = Literal[
    "cancel",
    "retry",
    "followup",
    "reassign",
    "confirm_proposal",
    "reject_proposal",
    "confirm_retry",
    "confirm_failure",
]
_DECISIONS = {"confirm_proposal", "reject_proposal"}
_UNKNOWN = {"confirm_retry", "confirm_failure"}
_PENDING = ("stopping", "ready", "held")


@dataclass(frozen=True, slots=True)
class RoomCommandReceipt:
    id: UUID
    status: str
    assignment_id: UUID | None
    proposal_id: UUID | None


def _receipt(command: RoomWorkCommand) -> RoomCommandReceipt:
    status = str(command.snapshot["receipt_status"])
    assignment_id = (
        command.result_assignment_id
        if status == "applied"
        and command.operation != "cancel"
        and command.operation != "confirm_failure"
        else command.expected_assignment_id
    )
    proposal = command.id if status == "proposed" else command.snapshot.get("proposal_id")
    return RoomCommandReceipt(
        command.id, status, assignment_id, UUID(str(proposal)) if proposal else None
    )


def _closed() -> ConflictError:
    return ConflictError("ROOM_WORK_PROPOSAL_CLOSED", "이미 결정되었거나 만료된 제안입니다.")


def _validate(operation: str, target: UUID | None, proposal: UUID | None) -> None:
    if (
        operation not in {"cancel", "retry", "followup", "reassign", *_DECISIONS, *_UNKNOWN}
        or (operation == "reassign") != (target is not None)
        or (operation in _DECISIONS) != (proposal is not None)
    ):
        raise ValidationError("ROOM_WORK_COMMAND_INVALID", "명령과 대상이 일치하지 않습니다.")


async def _user_scope(db: AsyncSession, command: RoomWorkCommand, user_id: UUID) -> OrgContext:
    return await resolve_private_actor(
        db, PrivateResourceActor(user_id, command.org_id, command.tenant_id)
    )


async def _terms(
    db: AsyncSession,
    scope: WorkScope,
    command: RoomWorkCommand,
    authz: AuthzService | None,
    *,
    retained: bool = False,
) -> dict[str, object]:
    if command.target_agent_id is None:
        raise stale()
    requester = await _user_scope(db, command, scope.request.requester_user_id)
    _, period, agent = await require_room_work_actor(
        db, requester, command.room_id, command.target_agent_id, retained=retained, authz=authz
    )
    if period.id != scope.request.member_period_id:
        raise room_not_found()
    return await consent_terms(db, requester, scope.request, agent, authz=authz)


async def _rotate(
    db: AsyncSession, command: RoomWorkCommand, scope: WorkScope, authz: AuthzService | None
) -> None:
    old = scope.current
    if command.target_agent_id is None or command.actor_user_id != scope.request.requester_user_id:
        raise room_not_found()
    if scope.room_generation != command.snapshot["room_generation"]:
        raise stale()
    command.result_assignment_id = uuid5(
        scope.task.id, f"attempt:{old.attempt_no + 1 if old else 1}"
    )
    command.status = "applied"
    db.add(command)
    await db.flush()
    new = await rotate_attempt(
        db,
        task=scope.task,
        previous=old,
        agent_id=command.target_agent_id,
        force_new_conversation=bool(
            "handoff" in command.snapshot
            or (old and old.outcome in {"stopped_interrupted", "confirmed_retry"})
        ),
        authz=authz,
    )
    if new.id != command.result_assignment_id:
        raise stale()
    if old is None and scope.request.routing_disposition == "open":
        # Preserve the original recommendation and the requester's actual first choice.
        scope.request.routing_verdict = {
            **(scope.request.routing_verdict or {}),
            "assignment": str(new.id),
            "confirmed_agent": str(new.agent_id),
        }


async def _check_replacement_budget(db: AsyncSession, scope: WorkScope) -> None:
    try:
        await check_assignment_budget(db, scope.request)
    except RoomBudgetExceeded as error:
        if (
            scope.current is None
            or scope.current.binding_id is None
            or error.reason not in DISPATCH_WAIT_BUDGET_REASONS
        ):
            raise
        # Its running predecessor can account for the pending spend. A bound
        # replacement rechecks the budget after that predecessor has settled.


async def _stop_or_rotate(
    db: AsyncSession, command: RoomWorkCommand, scope: WorkScope, authz: AuthzService | None
) -> None:
    old = scope.current
    if command.operation != "cancel" and command.status not in _PENDING:
        await _check_replacement_budget(db, scope)
    if old is not None:
        result = await stop_assignment(db, old)
        if result != "stopped":
            command.status = result
            return
        if command.operation == "cancel":
            command.status = "applied"
            return
        if old.binding_id is not None:
            # This transaction locked the predecessor's conversation/run. The next execution
            # starts with a new requester proof in a fresh transaction.
            command.status = "ready"
            return
    await _rotate(db, command, scope, authz)


async def _decide(
    db: AsyncSession,
    command: RoomWorkCommand,
    scope: WorkScope,
    proposal_id: UUID,
    authz: AuthzService | None,
) -> None:
    proposal = await db.scalar(
        select(RoomWorkCommand)
        .where(
            RoomWorkCommand.id == proposal_id,
            RoomWorkCommand.task_id == scope.task.id,
            RoomWorkCommand.room_id == command.room_id,
        )
        .execution_options(populate_existing=True)
    )
    if proposal is None:
        raise room_not_found()
    terms = await current_proposal_terms(db, scope, proposal, authz)
    command.target_agent_id = proposal.target_agent_id
    command.snapshot = {**command.snapshot, "terms": terms}
    if command.operation == "reject_proposal":
        command.status = proposal.status = "rejected"
    else:
        await _stop_or_rotate(db, command, scope, authz)
        proposal.status = "accepted"


async def current_proposal_terms(
    db: AsyncSession, scope: WorkScope, proposal: RoomWorkCommand, authz: AuthzService | None
) -> dict[str, object]:
    """Revalidate the same consent before listing a proposal and before applying it."""
    if proposal.task_id != scope.task.id or proposal.room_id != scope.task.room_id:
        raise room_not_found()
    if proposal.operation not in {"retry", "reassign"}:
        raise room_not_found()
    if (
        proposal.status != "proposed"
        or proposal.expires_at is None
        or (proposal.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC))
    ):
        raise _closed()
    scope.expect(proposal.expected_assignment_id)
    if proposal.snapshot.get("room_generation") != scope.room_generation or proposal.snapshot.get(
        "expected_state"
    ) != _state(scope.current):
        raise stale()
    proposer = await _user_scope(db, proposal, proposal.actor_user_id)
    await authorize_room(db, proposer, proposal.room_id, "can_manage_work", authz=authz)
    if (
        str(await active_period(db, proposer, proposal.room_id, authz=authz))
        != proposal.snapshot["actor_period"]
    ):
        raise room_not_found()
    terms = await _terms(db, scope, proposal, authz)
    if terms != proposal.snapshot["terms"]:
        raise stale()
    return terms


def _state(current: RoomAssignment | None) -> list[str | None]:
    return [current.status, current.wait_reason, current.outcome] if current else []


async def _check_retry_source(
    db: AsyncSession,
    actor: OrgContext,
    scope: WorkScope,
    command: RoomWorkCommand,
    version: int,
    authz: AuthzService | None,
) -> None:
    message = await db.scalar(
        select(RoomMessage)
        .join(
            RoomMessageVersion,
            (RoomMessageVersion.message_id == RoomMessage.id)
            & (RoomMessageVersion.room_id == RoomMessage.room_id)
            & (RoomMessageVersion.version == RoomMessage.current_version),
        )
        .where(
            RoomMessage.id == scope.request.message_id,
            RoomMessage.current_version == version,
            RoomMessage.member_period_id == scope.period_id,
            RoomMessageVersion.state.in_(("posted", "edited")),
        )
        .execution_options(populate_existing=True)
    )
    if message is None or scope.current is None:
        raise stale()
    await check_room_retry_input(
        db,
        message,
        actor=actor,
        agent_id=scope.current.agent_id,
        authz=authz,
        command_id=command.client_request_id,
        version=version,
    )


async def _apply(
    db: AsyncSession,
    actor: OrgContext,
    scope: WorkScope,
    command: RoomWorkCommand,
    proposal_id: UUID | None,
    authz: AuthzService | None,
) -> None:
    old = scope.current
    operation = command.operation
    pending = select(RoomWorkCommand.id).where(
        RoomWorkCommand.task_id == scope.task.id, RoomWorkCommand.status.in_(_PENDING)
    )
    if operation == "cancel":
        if old is None:
            raise stale()
        await authorize_room(
            db,
            actor,
            command.room_id,
            "can_request"
            if actor.user_id == scope.request.requester_user_id
            else "can_manage_work",
            authz=authz,
        )
        await db.execute(
            update(RoomWorkCommand)
            .where(
                RoomWorkCommand.task_id == scope.task.id,
                RoomWorkCommand.status.in_((*_PENDING, "proposed")),
            )
            .values(status="superseded")
        )
        if old.hold_reason == "confirmed_retry":
            # Cancel the queued retry. The predecessor's uncertain effect still
            # requires the requester to record an outcome before any later attempt.
            old.wait_reason, old.hold_reason = "result_unknown", None
        await _stop_or_rotate(db, command, scope, authz)
        return
    if await db.scalar(pending.limit(1)) is not None:
        raise ConflictError("ROOM_WORK_PENDING", "이 회차에 처리 중인 명령이 있습니다.")
    if operation in _UNKNOWN:
        if old is None or old.wait_reason != "result_unknown":
            raise stale()
        if operation == "confirm_failure":
            old.status, old.wait_reason, old.hold_reason, old.outcome = (
                "failed",
                None,
                None,
                "confirmed_failure",
            )
            command.status = "applied"
            return
        command.target_agent_id = old.agent_id
        command.snapshot = {
            **command.snapshot,
            "terms": await _terms(db, scope, command, authz, retained=True),
        }
        if (await effective_setting(db, PROJECTS_ROOMS, actor)).value is not True:
            old.status, old.wait_reason, old.hold_reason = "waiting", "held", "confirmed_retry"
            command.status = "held"
            return
        old.status, old.wait_reason, old.hold_reason, old.outcome = (
            "failed",
            None,
            None,
            "confirmed_retry",
        )
        await _rotate(db, command, scope, authz)
        return
    if proposal_id is not None:
        await _decide(db, command, scope, proposal_id, authz)
        return
    if old and old.wait_reason == "result_unknown":
        raise stale()
    if operation == "followup":
        if (
            old is None
            or old.status not in TERMINAL
            or old.hold_reason is not None
            or old.wait_reason is not None
            or actor.user_id != scope.request.requester_user_id
        ):
            raise stale()
        command.target_agent_id = old.agent_id
        command.snapshot = {**command.snapshot, "terms": await _terms(db, scope, command, authz)}
        await _rotate(db, command, scope, authz)
        return
    if operation == "retry":
        if old is None:
            raise stale()
        revision = command.snapshot.get("input_version")
        if type(revision) is int:
            if not room_version_retry_eligible(old, revision):
                raise stale()
            if old.status not in TERMINAL:
                command.snapshot = {**command.snapshot, "wait_for_predecessor": True}
        elif old.status not in TERMINAL:
            raise stale()
        command.target_agent_id = old.agent_id
    terms = await _terms(db, scope, command, authz)
    command.snapshot = {**command.snapshot, "terms": terms, "expected_state": _state(old)}
    input_version = command.snapshot.get("input_version")
    if type(input_version) is int:
        await _check_retry_source(db, actor, scope, command, input_version, authz)
    if actor.user_id != scope.request.requester_user_id:
        from app.services.room_notifications import notify_work_proposal

        command.status = "proposed"
        command.expires_at = datetime.now(UTC) + timedelta(minutes=settings.approval_ttl_minutes)
        await notify_work_proposal(db, command.id, scope.request)
        return
    if command.snapshot.get("wait_for_predecessor"):
        await _check_replacement_budget(db, scope)
        command.status = "ready"
        return
    await _stop_or_rotate(db, command, scope, authz)


async def apply_room_work_command(
    db: AsyncSession,
    context: OrgContext,
    room_id: UUID,
    task_id: UUID,
    *,
    expected_assignment_id: UUID | None,
    operation: Operation,
    client_request_id: UUID,
    target_agent_id: UUID | None = None,
    proposal_id: UUID | None = None,
    input_message_id: UUID | None = None,
    input_version: int | None = None,
    supplement_id: UUID | None = None,
    handoff: RoomHandoff | None = None,
    plan_step: int | None = None,
    authz: AuthzService | None = None,
) -> RoomCommandReceipt:
    _validate(operation, target_agent_id, proposal_id)
    if (operation == "followup") != (supplement_id is not None):
        raise ValidationError("ROOM_WORK_COMMAND_INVALID", "보충 지시가 회차와 일치하지 않습니다.")
    if (input_message_id is None) != (input_version is None) or (
        input_version is not None
        and (operation != "retry" or type(input_version) is not int or input_version < 1)
    ):
        raise ValidationError("ROOM_WORK_COMMAND_INVALID", "요청한 입력 버전이 올바르지 않습니다.")
    scope = await command_scope(db, context, room_id, task_id, operation, authz)
    if input_message_id is not None and scope.request.requester_user_id != context.user_id:
        raise room_not_found()
    args = {
        "target": str(target_agent_id) if target_agent_id else None,
        "proposal_id": str(proposal_id) if proposal_id else None,
        "input_message_id": str(input_message_id) if input_message_id is not None else None,
        "input_version": input_version,
        "supplement_id": str(supplement_id) if supplement_id else None,
    }
    if plan_step is not None:
        if scope.request.plan_state != "running" or operation != "reassign":
            raise stale()
        args["plan_step"] = plan_step
    if handoff is not None:
        if operation != "reassign" or context.user_id != scope.request.requester_user_id:
            raise room_not_found()
        args["handoff"] = handoff.model_dump(mode="json", by_alias=True)

    prior = await db.scalar(
        select(RoomWorkCommand).where(
            RoomWorkCommand.room_id == room_id,
            RoomWorkCommand.actor_user_id == context.user_id,
            RoomWorkCommand.client_request_id == client_request_id,
        )
    )
    if prior is not None:
        if prior.snapshot.get("actor_period") != str(scope.period_id):
            raise room_not_found()
        if (
            prior.task_id != task_id
            or prior.operation != operation
            or prior.expected_assignment_id != expected_assignment_id
            or prior.snapshot.get("handoff") != args.get("handoff")
            or prior.snapshot.get("plan_step") != plan_step
            or any(prior.snapshot.get(key) != value for key, value in args.items())
        ):
            raise ConflictError(
                "ROOM_WORK_KEY_CONFLICT", "같은 요청 ID로 다른 명령이 접수되었습니다."
            )
        return _receipt(prior)
    if input_message_id is not None and scope.request.message_id != input_message_id:
        raise room_not_found()
    if scope.current is None and scope.request.routing_disposition in ("dismissed", "canceled"):
        raise stale()
    scope.expect(expected_assignment_id)
    effective_version = (
        scope.current.input_version if scope.current else scope.request.input_version
    )
    if input_version is not None:
        effective_version = input_version
    effective_supplement = supplement_id
    if effective_supplement is None and input_version is None and scope.current is not None:
        effective_supplement = scope.current.supplement_id
    handoff_digest = None
    if handoff:
        from app.services.room_handoffs import checked_handoff

        if scope.current is None or target_agent_id is None:
            raise room_not_found()
        checked = await checked_handoff(
            db,
            context,
            scope.request,
            scope.current,
            target_agent_id,
            handoff,
            authz or current_authz(),
        )
        handoff_digest = checked.progress_digest
        repeated = await db.scalar(
            select(RoomWorkCommand.id)
            .where(
                RoomWorkCommand.task_id == task_id,
                RoomWorkCommand.room_id == room_id,
                RoomWorkCommand.target_agent_id == target_agent_id,
                RoomWorkCommand.status == "applied",
                RoomWorkCommand.snapshot["handoff_digest"].as_string() == handoff_digest,
            )
            .limit(1)
        )
        if repeated:
            raise ConflictError(
                "ROOM_HANDOFF_NO_PROGRESS", "같은 담당자가 같은 자료로 처리한 인계입니다."
            )
        effective_version = effective_supplement = None
    command = RoomWorkCommand(
        id=uuid4(),
        room_id=room_id,
        request_id=scope.request.id,
        task_id=task_id,
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        actor_user_id=context.user_id,
        expected_assignment_id=expected_assignment_id,
        target_agent_id=target_agent_id,
        client_request_id=client_request_id,
        operation=operation,
        status="applied",
        snapshot={
            **args,
            **({"handoff_digest": handoff_digest} if handoff else {}),
            "effective_supplement_id": str(effective_supplement) if effective_supplement else None,
            "effective_input_version": effective_version,
            "effective_input_message_id": str(scope.request.message_id)
            if effective_version
            else None,
            "actor_period": str(scope.period_id),
            "room_generation": scope.room_generation,
        },
    )
    await _apply(db, context, scope, command, proposal_id, authz)
    db.add(command)
    status = command.status
    if status == "ready":
        status = "waiting" if command.snapshot.get("wait_for_predecessor") else "stopping"
    command.snapshot = {**command.snapshot, "receipt_status": status}
    await db.flush()
    return _receipt(command)


def _end_deferred(command: RoomWorkCommand, scope: WorkScope, status: str) -> None:
    old = scope.current
    if command.status == "held" and old and old.hold_reason == "confirmed_retry":
        # The original outcome still needs a decision if its approved retry cannot start.
        old.status, old.wait_reason, old.hold_reason = "waiting", "result_unknown", None
    command.status = status


async def advance_room_work_command(
    db: AsyncSession, command_id: UUID, *, authz: AuthzService | None = None
) -> None:
    """A worker read discovers the actor. Acquire the same room lock and recheck everything."""
    command = await db.get(RoomWorkCommand, command_id)
    if command is None or command.status not in _PENDING:
        return
    bound = db.info.get(SCOPE_INFO_KEY)
    if bound is not None and (
        bound.get("app.tenant_id") != str(command.tenant_id)
        or bound.get("app.user_id") != str(command.actor_user_id)
        or db.info.get(ORG_INFO_KEY) != command.org_id
    ):
        raise room_not_found()
    try:
        actor = await _user_scope(db, command, command.actor_user_id)
        scope = await command_scope(
            db, actor, command.room_id, command.task_id, command.operation, authz
        )
    except AppError as error:
        if error.code == "ROOM_READ_ONLY":
            return
        if error.status not in {403, 404}:
            raise
        # A revocation can prevent acquiring the original actor's room lock.
        # Settle only a still-pending command; never overwrite a racing acceptance.
        await db.execute(
            update(RoomWorkCommand)
            .where(RoomWorkCommand.id == command_id, RoomWorkCommand.status.in_(_PENDING))
            .values(status="superseded")
        )
        return
    await db.refresh(command)
    if command.status not in _PENDING:
        return
    if (
        command.snapshot.get("room_generation") != scope.room_generation
        or command.snapshot["actor_period"] != str(scope.period_id)
        or (scope.current.id if scope.current else None) != command.expected_assignment_id
    ):
        command.status = "superseded"
        return
    if command.operation == "cancel":
        await _stop_or_rotate(db, command, scope, authz)
        return
    if actor.user_id != scope.request.requester_user_id:
        raise room_not_found()
    try:
        terms = await _terms(db, scope, command, authz)
    except AppError as e:
        if e.code == "ROOM_READ_ONLY":
            return
        if e.status in {403, 404}:
            _end_deferred(command, scope, "superseded")
            return
        raise
    if terms != command.snapshot.get("terms"):
        _end_deferred(command, scope, "superseded")
        return
    if command.snapshot.get("wait_for_predecessor"):
        old = scope.current
        if old is None or old.wait_reason == "result_unknown":
            _end_deferred(command, scope, "superseded")
            return
        if old.status not in TERMINAL or old.hold_reason:
            return
    if command.status in {"held", "ready"}:
        try:
            await check_assignment_budget(db, scope.request)
            if "handoff" in command.snapshot:
                from app.services.room_handoffs import checked_handoff

                if scope.current is None or command.target_agent_id is None:
                    raise stale()
                material = await checked_handoff(
                    db,
                    actor,
                    scope.request,
                    scope.current,
                    command.target_agent_id,
                    RoomHandoff.model_validate(command.snapshot["handoff"]),
                    authz or current_authz(),
                )
                if material.progress_digest != command.snapshot.get("handoff_digest"):
                    raise GateRejected(GateReason.STALE_POLICY)
            else:
                await check_deferred_room_message(db, scope.request, command, actor, authz)
        except GateRejected as error:
            if error.reason == GateReason.STALE_POLICY or error.status == 422:
                _end_deferred(command, scope, "rejected")
                return
            raise
        except RoomBudgetExceeded as error:
            if error.reason in DISPATCH_WAIT_BUDGET_REASONS:
                return
            _end_deferred(command, scope, "rejected")
            return
        except AppError as error:
            if error.status not in {403, 404, 409}:
                raise
            _end_deferred(command, scope, "superseded")
            return
    if command.status == "held":
        old = scope.current
        if old is None or old.hold_reason != "confirmed_retry":
            command.status = "superseded"
            return
        old.status, old.wait_reason, old.hold_reason, old.outcome = (
            "failed",
            None,
            None,
            "confirmed_retry",
        )
        await _rotate(db, command, scope, authz)
    elif command.status == "ready":
        if (
            scope.current is None
            or scope.current.status not in TERMINAL
            or scope.current.hold_reason
        ):
            command.status = "superseded"
            return
        await _rotate(db, command, scope, authz)
    else:
        await _stop_or_rotate(db, command, scope, authz)
