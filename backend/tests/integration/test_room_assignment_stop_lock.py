"""A stop command must release its room lock even when the physical worker owns the run."""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz.organization_execution_gateway import lock_room_command
from app.database import tenant_session
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment, RoomTask
from app.services.conversation_run_state import transition_run
from app.services.room_work_stop import stop_assignment
from tests.authz.i06_rls_lab import RlsLab, async_url
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.rooms.room_execution_fixture import seed_unit_room_execution


async def test_worker_run_lock_never_deadlocks_a_room_stop(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    admin = create_async_engine(async_url(lab.admin_url))
    try:
        async with AsyncSession(admin, expire_on_commit=False) as db:
            rows = await seed_unit_room_execution(db)
            rows.run.worker_instance_id = "owner"
            await db.commit()
    finally:
        await admin.dispose()

    async with (
        tenant_session(rows.actor, maker=sessions) as worker,
        tenant_session(rows.actor, maker=sessions) as command,
    ):
        await worker.get_one(ConversationRun, rows.run.id, with_for_update=True)
        worker_pid = await worker.scalar(text("SELECT pg_backend_pid()"))
        await lock_room_command(command, rows.actor, rows.room.id)
        await command.get_one(RoomTask, rows.task.id, with_for_update=True)
        attempt = await command.get_one(RoomAssignment, rows.assignment.id, with_for_update=True)

        async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
            waiting = tasks.create_task(
                worker.get_one(RoomAssignment, rows.assignment.id, with_for_update=True)
            )
            while not await command.scalar(
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": worker_pid}
            ):
                assert not waiting.done()
                await asyncio.sleep(0.01)
            assert await stop_assignment(command, attempt) == "stopping"
            await command.commit()
            assert (await waiting).wait_reason == "stop"
            await worker.commit()

        await lock_room_command(command, rows.actor, rows.room.id)
        await command.get_one(RoomTask, rows.task.id, with_for_update=True)
        attempt = await command.get_one(RoomAssignment, rows.assignment.id, with_for_update=True)
        assert await stop_assignment(command, attempt) == "stopping"
        await command.commit()
        run = await worker.get_one(
            ConversationRun, rows.run.id, with_for_update=True, populate_existing=True
        )
        assert run.status == "canceling" and run.cancellation_acknowledged_at is None
        await transition_run(worker, run, "canceled", cancellation_ack_worker_id="owner")
        await worker.commit()

        await lock_room_command(command, rows.actor, rows.room.id)
        await command.get_one(RoomTask, rows.task.id, with_for_update=True)
        attempt = await command.get_one(
            RoomAssignment, rows.assignment.id, with_for_update=True, populate_existing=True
        )
        assert await stop_assignment(command, attempt) == "stopped"
        assert (attempt.status, attempt.wait_reason, attempt.hold_reason) == (
            "canceled",
            None,
            None,
        )
        await command.commit()
