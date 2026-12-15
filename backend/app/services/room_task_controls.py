"""Room command adapters for existing work. Assignment controls never accept arbitrary text."""

from dataclasses import dataclass
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.room_access import authorize_room, room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.room_work_audience import RoomPostAudience, require_room_work_audience
from app.authz.service import AuthzService
from app.conversation_gate.room_delivery import check_room_control_input
from app.models.room_journal import RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.room_work_command import RoomWorkCommand
from app.schemas.room_command_base import RoomCommandBase
from app.schemas.room_handoff import RoomHandoff
from app.services.room_work_command_scope import stale
from app.services.room_work_commands import Operation, apply_room_work_command


class RoomCancel(RoomCommandBase):
    operation: Literal["room_cancel"]
    assignment_id: UUID = Field(alias="assignmentId")


class RoomRetry(RoomCommandBase):
    operation: Literal["room_retry"]
    assignment_id: UUID = Field(alias="assignmentId")
    message_id: UUID = Field(alias="messageId")
    expected_version: int = Field(alias="expectedVersion", strict=True, ge=1, le=2_147_483_647)


class _TaskTarget(RoomCommandBase):
    task_id: UUID = Field(alias="taskId")
    expected_assignment_id: UUID | None = Field(alias="expectedAssignmentId")


class RoomAssign(_TaskTarget):
    operation: Literal["room_assign"]
    agent_id: UUID = Field(alias="agentId")
    plan_token: str | None = Field(
        default=None,
        alias="planToken",
        pattern=r"^[0-9a-f]{64}$",
        exclude_if=lambda value: value is None,
    )
    handoff: RoomHandoff | None = Field(default=None, exclude_if=lambda value: value is None)
    opinion_peer_ids: tuple[UUID, ...] | None = Field(
        default=None,
        alias="opinionPeerIds",
        min_length=1,
        max_length=7,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def distinct_contributors(self) -> Self:
        peers = self.opinion_peer_ids
        if peers is not None and (
            self.expected_assignment_id is not None
            or self.handoff is not None
            or self.plan_token is not None
            or len(set(peers)) != len(peers)
            or self.agent_id in peers
        ):
            raise ValueError("Independent opinions need distinct agents on an unassigned task")
        return self


class RoomConfirm(_TaskTarget):
    operation: Literal["room_confirm"]
    expected_assignment_id: UUID = Field(alias="expectedAssignmentId")
    decision: Literal["retry", "failure"]


class RoomDecideAssignment(_TaskTarget):
    operation: Literal["room_decide_assignment"]
    proposal_id: UUID = Field(alias="proposalId")
    decision: Literal["accept", "reject"]


type RoomTaskControl = Annotated[
    RoomCancel | RoomRetry | RoomAssign | RoomConfirm | RoomDecideAssignment,
    Field(discriminator="operation"),
]


def task_control_starts_work(command: RoomTaskControl) -> bool:
    return (
        isinstance(command, (RoomRetry, RoomAssign))
        or (isinstance(command, RoomConfirm) and command.decision == "retry")
        or (isinstance(command, RoomDecideAssignment) and command.decision == "accept")
    )


@dataclass(frozen=True, slots=True)
class _ControlTarget:
    request: RoomRequest
    requester: OrgContext
    task_id: UUID
    attempt_id: UUID | None
    agent_id: UUID | None


async def _target_ids(
    db: AsyncSession, actor: OrgContext, room_id: UUID, command: RoomTaskControl
) -> tuple[UUID, UUID | None, UUID | None]:
    if isinstance(command, (RoomCancel, RoomRetry)):
        attempt_id = command.assignment_id
    else:
        attempt_id = command.expected_assignment_id
        if attempt_id is None:
            return command.task_id, None, None
    row = (
        await db.execute(
            select(RoomAssignment.task_id, RoomAssignment.agent_id).where(
                RoomAssignment.id == attempt_id,
                RoomAssignment.tenant_id == actor.tenant_id,
                RoomAssignment.org_id == actor.org_id,
                RoomAssignment.room_id == room_id,
            )
        )
    ).one_or_none()
    if row is None or (isinstance(command, _TaskTarget) and command.task_id != row.task_id):
        raise room_not_found()
    return row.task_id, attempt_id, row.agent_id


def _operation(command: RoomTaskControl) -> Operation:
    if isinstance(command, RoomRetry):
        return "retry"
    if isinstance(command, RoomCancel):
        return "cancel"
    if isinstance(command, RoomAssign):
        return "reassign"
    if isinstance(command, RoomConfirm):
        return "confirm_retry" if command.decision == "retry" else "confirm_failure"
    return "confirm_proposal" if command.decision == "accept" else "reject_proposal"


async def authorize_task_control(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    command: RoomTaskControl,
    *,
    authz: AuthzService | None,
    replay: bool,
) -> _ControlTarget:
    """Reauthorize the target even after a newer attempt replaces it."""
    await authorize_room(db, actor, room_id, access="read", authz=authz)
    task_id, attempt_id, agent_id = await _target_ids(db, actor, room_id, command)
    request = await db.scalar(
        select(RoomRequest)
        .join(RoomTask, RoomTask.request_id == RoomRequest.id)
        .where(
            RoomTask.id == task_id,
            RoomTask.room_id == room_id,
            RoomRequest.room_id == room_id,
            RoomRequest.tenant_id == actor.tenant_id,
            RoomRequest.org_id == actor.org_id,
        )
    )
    if request is None or (request.automation_event_id and not isinstance(command, RoomCancel)):
        raise room_not_found()
    post = await require_room_work_audience(
        db, actor, room_id, RoomPostAudience(request.message_id), authz=authz
    )
    if (
        isinstance(command, RoomAssign)
        and command.handoff is not None
        and (attempt_id is None or actor.user_id != request.requester_user_id)
    ):
        raise room_not_found()
    if (
        isinstance(command, RoomAssign)
        and (command.plan_token is not None or command.opinion_peer_ids is not None)
        and (
            command.handoff is not None
            or attempt_id is not None
            or actor.user_id != request.requester_user_id
        )
    ):
        raise room_not_found()
    requester = actor
    if request.requester_user_id == actor.user_id:
        if post.member_period_id != request.member_period_id:
            raise room_not_found()
    else:
        if not isinstance(command, (RoomAssign, RoomCancel)):
            raise room_not_found()
        await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
        if isinstance(command, RoomAssign):
            requester = await resolve_private_actor(
                db, PrivateResourceActor(request.requester_user_id, actor.org_id, actor.tenant_id)
            )
    if isinstance(command, RoomRetry) and command.message_id != request.message_id:
        raise room_not_found()
    if isinstance(command, RoomCancel):
        if request.requester_user_id == actor.user_id:
            await authorize_room(db, actor, room_id, "can_request", authz=authz)
        return _ControlTarget(request, requester, task_id, attempt_id, agent_id)
    if isinstance(command, RoomConfirm) and command.decision == "failure":
        return _ControlTarget(request, requester, task_id, attempt_id, agent_id)
    if isinstance(command, RoomAssign):
        agent_id = command.agent_id
    if isinstance(command, RoomDecideAssignment):
        agent_id = await db.scalar(
            select(RoomWorkCommand.target_agent_id).where(
                RoomWorkCommand.id == command.proposal_id,
                RoomWorkCommand.room_id == room_id,
                RoomWorkCommand.task_id == task_id,
                RoomWorkCommand.request_id == request.id,
                RoomWorkCommand.expected_assignment_id == attempt_id,
                RoomWorkCommand.operation.in_(("reassign", "retry")),
            )
        )
    if agent_id is None:
        raise room_not_found()
    state = await load_room_work_actor(
        db, requester, room_id, agent_id, authz or current_authz(), include_policy=False
    )
    if not replay and not isinstance(command, RoomConfirm):
        require_room_writable(state)
    if state.period.id != request.member_period_id:
        raise room_not_found()
    if replay and isinstance(command, RoomAssign) and command.opinion_peer_ids:
        for peer_id in command.opinion_peer_ids:
            peer = await load_room_work_actor(
                db, requester, room_id, peer_id, authz or current_authz(), include_policy=False
            )
            if peer.period.id != request.member_period_id:
                raise room_not_found()
    if isinstance(command, (RoomRetry, RoomConfirm)):
        original_roster = await db.scalar(
            select(RoomAssignment.room_agent_id).where(
                RoomAssignment.id == attempt_id,
                RoomAssignment.room_id == room_id,
                RoomAssignment.request_id == request.id,
                RoomAssignment.task_id == task_id,
            )
        )
        if original_roster != state.roster.id:
            raise room_not_found()
    return _ControlTarget(request, requester, task_id, attempt_id, agent_id)


async def _check_control_source(
    db: AsyncSession,
    actor: OrgContext,
    target: _ControlTarget,
    command: RoomTaskControl,
    authz: AuthzService | None,
) -> None:
    request = target.request
    if target.agent_id is None:
        raise room_not_found()
    if isinstance(command, RoomAssign) and command.handoff is not None:
        from app.services.room_handoffs import checked_handoff

        if target.attempt_id is None:
            raise room_not_found()
        previous = await db.get_one(RoomAssignment, target.attempt_id)
        await checked_handoff(
            db,
            target.requester,
            request,
            previous,
            command.agent_id,
            command.handoff,
            authz or current_authz(),
        )
        return
    source = await db.scalar(
        select(RoomMessage)
        .join(
            RoomMessageVersion,
            (RoomMessageVersion.room_id == RoomMessage.room_id)
            & (RoomMessageVersion.message_id == RoomMessage.id)
            & (RoomMessageVersion.version == RoomMessage.current_version),
        )
        .where(
            RoomMessage.room_id == request.room_id,
            RoomMessage.id == request.message_id,
            RoomMessageVersion.state.in_(("posted", "edited")),
        )
    )
    if source is None:
        raise stale()
    version = request.input_version
    if target.attempt_id is not None:
        version = await db.scalar(
            select(RoomAssignment.input_version).where(
                RoomAssignment.id == target.attempt_id,
                RoomAssignment.task_id == target.task_id,
                RoomAssignment.input_message_id == source.id,
            )
        )
    if version is None:
        raise stale()
    await check_room_control_input(
        db,
        source,
        actor=target.requester,
        agent_id=target.agent_id,
        authz=authz,
        command_id=command.client_request_id,
        version=version,
        command_actor=actor,
    )


async def execute_task_control(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    command: RoomTaskControl,
    *,
    authz: AuthzService | None,
    plan_step: int | None = None,
) -> dict[str, object]:
    room = await lock_room_command(db, actor, room_id)
    target = await authorize_task_control(db, actor, room_id, command, authz=authz, replay=False)
    if isinstance(command, RoomAssign) and (
        command.plan_token is not None or command.opinion_peer_ids is not None
    ):
        from app.services.room_collaboration import plan_token, start_plan
        from app.services.room_timeline_scope import timeline_scope

        selected = ()
        if command.opinion_peer_ids is not None:
            selected = (command.agent_id, *command.opinion_peer_ids)
        elif command.plan_token != plan_token(target.request) or (
            target.request.routing_verdict or {}
        ).get("candidate") != str(command.agent_id):
            raise stale()
        scope = await timeline_scope(db, actor, room_id=room_id, authz=authz or current_authz())
        await start_plan(
            db,
            actor,
            authz or current_authz(),
            room,
            target.request,
            target.task_id,
            scope,
            automatic=False,
            selected_opinions=selected,
        )
        return {
            "taskId": str(target.task_id),
            "workStatus": "waiting",
        }
    if task_control_starts_work(command) and not isinstance(command, RoomRetry):
        await _check_control_source(db, actor, target, command, authz)
    receipt = await apply_room_work_command(
        db,
        actor,
        room_id,
        target.task_id,
        expected_assignment_id=target.attempt_id,
        operation=_operation(command),
        client_request_id=command.client_request_id,
        target_agent_id=command.agent_id if isinstance(command, RoomAssign) else None,
        plan_step=plan_step,
        handoff=command.handoff if isinstance(command, RoomAssign) else None,
        proposal_id=command.proposal_id if isinstance(command, RoomDecideAssignment) else None,
        input_message_id=command.message_id if isinstance(command, RoomRetry) else None,
        input_version=command.expected_version if isinstance(command, RoomRetry) else None,
        authz=authz,
    )
    result: dict[str, object] = {"taskId": str(target.task_id), "workStatus": receipt.status}
    if receipt.assignment_id is not None:
        result["assignmentId"] = str(receipt.assignment_id)
    if receipt.proposal_id is not None:
        result["proposalId"] = str(receipt.proposal_id)
    return result
