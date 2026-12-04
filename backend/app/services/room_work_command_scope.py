"""Load and authorize the exact room request and current attempt of an internal command."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.exceptions import ConflictError
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask

TERMINAL = {"completed", "failed", "canceled", "rejected"}


def room_version_retry_eligible(current: RoomAssignment, input_version: int) -> bool:
    """An active attempt can finish before a strictly newer revision takes its turn."""
    if (
        not current.is_current
        or input_version < 1
        or current.hold_reason is not None
        or current.wait_reason in {"result_unknown", "stop", "held", "reassignment"}
    ):
        return False
    return current.status in TERMINAL or (
        current.status in {"queued", "running", "waiting"}
        and current.input_version is not None
        and input_version > current.input_version
    )


def stale() -> ConflictError:
    return ConflictError("ROOM_WORK_STALE", "작업의 배정 회차나 실행 조건이 바뀌었습니다.")


async def active_period(
    db: AsyncSession, actor: OrgContext, room_id: UUID, *, authz: AuthzService | None
) -> UUID:
    period = await db.scalar(
        room_execution_period(
            actor, room_id, multiplayer=rooms_multiplayer(authz or current_authz())
        )
    )
    if period is None:
        raise room_not_found()
    return period


@dataclass(frozen=True)
class WorkScope:
    task: RoomTask
    request: RoomRequest
    current: RoomAssignment | None
    period_id: UUID
    room_generation: int

    def expect(self, expected_id: UUID | None) -> None:
        if (self.current.id if self.current else None) != expected_id:
            raise stale()


async def command_scope(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    task_id: UUID,
    operation: str,
    authz: AuthzService | None,
) -> WorkScope:
    room = await lock_room_command(db, actor, room_id)
    await authorize_room(db, actor, room_id, access="read", authz=authz)
    row = (
        await db.execute(
            select(RoomTask, RoomRequest)
            .join(RoomRequest, RoomTask.request_id == RoomRequest.id)
            .where(RoomTask.room_id == room_id, RoomTask.id == task_id)
            .with_for_update(of=RoomRequest)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise room_not_found()
    task, request = row
    period = await active_period(db, actor, room_id, authz=authz)
    if actor.user_id == request.requester_user_id:
        if period != request.member_period_id:
            raise room_not_found()
    elif operation in {"cancel", "retry", "reassign"}:
        await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
    else:
        raise room_not_found()
    await db.execute(select(RoomTask.id).where(RoomTask.id == task_id).with_for_update())
    current = await db.scalar(
        select(RoomAssignment)
        .where(RoomAssignment.task_id == task_id, RoomAssignment.is_current.is_(True))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return WorkScope(task, request, current, period, room.work_generation)
