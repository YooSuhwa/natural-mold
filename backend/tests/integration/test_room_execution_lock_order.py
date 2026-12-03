"""Room work commands and physical-run claims serialize before claiming a hidden conversation."""

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.execution_lock_cursor import ExecutionProofError
from app.authz.fake import FakeAuthz
from app.authz.organization_execution_gateway import (
    acquire_execution_proof,
    lock_room_command,
    prepare_delivery_key,
)
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from app.database import tenant_session
from app.exceptions import AppError
from app.models.room import RoomMemberPeriod
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def _seed(lab: RlsLab) -> ExecutionRows:
    admin = create_async_engine(async_url(lab.admin_url))
    try:
        async with async_sessionmaker(admin, expire_on_commit=False)() as db:
            rows = await seed_unit_room_execution(db)
            await prepare_delivery_key(db, rows.actor)
            await db.commit()
            return rows
    finally:
        await admin.dispose()


async def test_worker_waits_for_room_command_and_freshly_checks_closed_member_period(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    with rls_lab() as lab:
        rows = await _seed(lab)
        engine = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with (
                tenant_session(rows.actor, maker=sessions) as holder,
                tenant_session(rows.actor, maker=sessions) as worker,
            ):
                ctx = await room_context_for_run(worker, rows.run.id, authz=authz)
                assert ctx.member_period_id == rows.period.id
                await worker.commit()
                assert (
                    await lock_room_command(holder, rows.actor, rows.room.id)
                ).id == rows.room.id
                worker_pid = await worker.scalar(text("SELECT pg_backend_pid()"))
                assert isinstance(worker_pid, int)

                async def claim() -> None:
                    with pytest.raises(AppError) as denied:
                        await acquire_execution_proof(
                            worker,
                            ctx,
                            root_agent_id=rows.agent.id,
                            conversation_ids=(rows.conversation.id,),
                        )
                    assert denied.value.status == 404
                    # The claim already took the room and lower locks. Only a fresh
                    # transaction can start again from the prefix.
                    with pytest.raises(ExecutionProofError) as discarded:
                        await acquire_execution_proof(worker, rows.actor)
                    assert discarded.value.code == "execution_proof_required"

                async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
                    contender = tasks.create_task(claim())
                    while not await holder.scalar(
                        text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                        {"pid": worker_pid},
                    ):
                        if contender.done():
                            await contender
                            pytest.fail("The worker did not wait for the command's room lock")
                        await asyncio.sleep(0.01)
                    statement = await holder.scalar(
                        text("SELECT query FROM pg_stat_activity WHERE pid = :pid"),
                        {"pid": worker_pid},
                    )
                    assert isinstance(statement, str) and "FROM rooms" in statement
                    period = await holder.get(RoomMemberPeriod, rows.period.id)
                    assert period is not None
                    period.ended_at = period.joined_at
                    await holder.commit()
        finally:
            await engine.dispose()
