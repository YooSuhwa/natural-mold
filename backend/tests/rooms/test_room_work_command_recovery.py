"""Room command recovery isolates receipts and retries unfinished work fairly."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.database import SCOPE_INFO_KEY, bind_tenant, session_org, session_tenant
from app.exceptions import AppError
from app.models.organization import OrganizationMember
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.services import room_work_command_recovery as recovery
from app.services.conversation_run_state import transition_run
from app.services.room_work_commands import apply_room_work_command
from app.services.rooms_participants import invite_agent
from tests.authz.e01_support import add_agent
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


def _receipt(rows: ExecutionRows, status: str, due: datetime) -> RoomWorkCommand:
    return RoomWorkCommand(
        id=uuid4(),
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        expected_assignment_id=rows.assignment.id,
        actor_user_id=rows.actor.user_id,
        client_request_id=uuid4(),
        operation="reassign",
        target_agent_id=rows.agent.id,
        status=status,
        snapshot={},
        next_check_at=due,
    )


async def test_retry_after_error_rolls_back_only_the_failed_command(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    rows = await seed_unit_room_execution(db)
    due = datetime.now(UTC) - timedelta(minutes=10)
    broken = _receipt(rows, "stopping", due)
    held = _receipt(rows, "held", due + timedelta(seconds=1))
    future = _receipt(rows, "held", due + timedelta(hours=1))
    applied = _receipt(rows, "applied", due)
    proposed = _receipt(rows, "proposed", due)
    db.add_all([broken, held, future, applied, proposed])
    await db.commit()
    seen: list[UUID] = []

    async def advance(scoped: AsyncSession, command_id: UUID) -> None:
        assert session_tenant(scoped) == rows.actor.tenant_id
        assert session_org(scoped) == rows.actor.org_id
        assert scoped.info[SCOPE_INFO_KEY]["app.user_id"] == str(rows.actor.user_id)
        command = await scoped.get_one(RoomWorkCommand, command_id)
        command.status = "applied"
        await scoped.flush()
        seen.append(command_id)
        if command_id == broken.id and seen.count(command_id) == 1:
            raise AppError("authz_unavailable", "조건을 확인할 수 없습니다.", 503)

    monkeypatch.setattr(recovery, "advance_room_work_command", advance)
    assert await recovery.recover_room_commands() == 2
    assert seen == [broken.id, held.id]
    await db.refresh(broken)
    await db.refresh(held)
    assert broken.status == "stopping"
    assert held.status == "applied"
    assert broken.next_check_at.replace(tzinfo=UTC) > due
    # Simulate the next time this failed command is due.
    broken.next_check_at = due
    await db.commit()
    assert await recovery.recover_room_commands() == 1
    assert seen == [broken.id, held.id, broken.id]
    assert (
        await db.scalar(select(RoomWorkCommand.status).where(RoomWorkCommand.id == broken.id))
        == "applied"
    )


async def test_second_worker_passes_a_busy_receipt_in_a_bounded_batch(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    rows = await seed_unit_room_execution(db)
    oldest = datetime.now(UTC) - timedelta(hours=1)
    still_stopping = _receipt(rows, "stopping", oldest)
    ready = _receipt(rows, "ready", oldest + timedelta(seconds=1))
    db.add_all([still_stopping, ready])
    await db.commit()
    seen: list[UUID] = []

    async def advance(scoped: AsyncSession, command_id: UUID) -> None:
        seen.append(command_id)
        if command_id == still_stopping.id:
            # Another leader tick starts after discovery, before this attempt returns.
            assert await recovery.recover_room_commands(limit=1) == 1
        else:
            command = await scoped.get_one(RoomWorkCommand, command_id)
            command.status = "applied"

    monkeypatch.setattr(recovery, "advance_room_work_command", advance)
    assert await recovery.recover_room_commands(limit=1) == 1
    assert seen == [still_stopping.id, ready.id]
    await db.refresh(ready)
    assert ready.status == "applied"


@pytest.fixture
async def stopping_reassignment(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> tuple[ExecutionRows, RoomWorkCommand]:
    monkeypatch.setattr("app.database.async_session", TestSession)
    rows = await seed_unit_room_execution(db)
    target = await add_agent(db)
    authz = direct_work_authz(rows.room, [rows.agent, target])
    await bind_request_authz(authz)
    await bind_tenant(db, rows.actor)
    await invite_agent(db, rows.actor, rows.room, authz, agent_id=target.id, role="member")
    rows.run.worker_instance_id = "original-worker"
    await db.commit()
    receipt = await apply_room_work_command(
        db,
        rows.actor,
        rows.room.id,
        rows.task.id,
        operation="reassign",
        expected_assignment_id=rows.assignment.id,
        client_request_id=uuid4(),
        target_agent_id=target.id,
        authz=authz,
    )
    await db.commit()
    assert receipt.status == "stopping"
    return rows, await db.get_one(RoomWorkCommand, receipt.id)


async def test_reassignment_recovery_requires_physical_stop_ack(
    db: AsyncSession, stopping_reassignment: tuple[ExecutionRows, RoomWorkCommand]
) -> None:
    rows, command = stopping_reassignment
    assert await recovery.recover_room_commands() == 1
    await db.refresh(rows.run)
    assert rows.run.status == "canceling" and rows.run.cancellation_acknowledged_at is None
    await db.refresh(command)
    assert command.status == "stopping"

    # The stale worker sweep can end the run but cannot ACK the external action.
    await transition_run(db, rows.run, "stale", error_code="worker_heartbeat_timeout")
    command.next_check_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()
    assert await recovery.recover_room_commands() == 1
    await db.refresh(rows.assignment)
    await db.refresh(command)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")
    assert command.status == "result_unknown"
    assert (
        await db.scalar(
            select(func.count())
            .select_from(RoomAssignment)
            .where(RoomAssignment.task_id == rows.task.id)
        )
        == 1
    )


@pytest.mark.parametrize("revoked", ["room", "organization"])
async def test_recovery_retires_reassignment_revoked_after_stop(
    db: AsyncSession, stopping_reassignment: tuple[ExecutionRows, RoomWorkCommand], revoked: str
) -> None:
    rows, command = stopping_reassignment
    await db.refresh(rows.run)
    assert rows.run.status == "canceling"
    await transition_run(db, rows.run, "canceled", cancellation_ack_worker_id="original-worker")
    await db.commit()
    assert await recovery.recover_room_commands() == 1
    await db.refresh(command)
    assert command.status == "ready" and rows.run.cancellation_acknowledged_at is not None

    if revoked == "room":
        rows.period.ended_at = datetime.now(UTC)
    else:
        member = await db.get_one(OrganizationMember, (rows.actor.org_id, rows.actor.user_id))
        member.status = "removed"
    due = datetime.now(UTC) - timedelta(minutes=1)
    command.next_check_at = due
    await db.commit()
    assert await recovery.recover_room_commands() == 1
    await db.refresh(command)
    assert command.status == "superseded" and command.result_assignment_id is None

    # Make it due again so the second scan proves terminal exclusion.
    command.next_check_at = due
    await db.commit()
    assert await recovery.recover_room_commands() == 0
    assert list(
        await db.scalars(select(RoomAssignment.id).where(RoomAssignment.task_id == rows.task.id))
    ) == [rows.assignment.id]
