"""PostgreSQL owns the UTC minute and serializes reservations across workers."""

import asyncio
import multiprocessing
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from multiprocessing.connection import Connection
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from alembic import command
from app import database
from app.approvals import emergency
from app.config import settings
from app.models.audit_event import AuditEvent
from app.models.emergency_stop import EmergencyStop
from app.models.resource_policy import ResourcePolicy, ToolCallWindow
from app.services.retention.sweep import purge_tool_windows
from app.tool_gateway.contracts import PreparedCall, ToolCallContext, ToolResult
from app.tool_gateway.executors.builtin import BuiltinExecutor
from app.tool_gateway.executors.common import descriptor
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.limits import reserve_window
from app.tools.risk import builtin_tool_risk
from tests.authz.company_administration_migration_fixture import _runner_dsns
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.tenant_members_native_fixture import (
    NativeSessions,
    login,
    native_clients,
    seed_admin_race,
)
from tests.authz.tenant_members_native_fixture import (
    tenant_member_native_sessions as tenant_member_native_sessions,
)

pytestmark = pytest.mark.integration

KEY = "builtin:web_search"
REVISION = "gw05_tool_limits"


@pytest.fixture
async def scoped_writer(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    writers: dict[sa.engine.URL, AsyncEngine] = {}
    monkeypatch.setattr(database, "_guardrail_metadata_engines", writers)
    try:
        yield
    finally:
        for writer in writers.values():
            await writer.dispose()


@pytest.mark.usefixtures("scoped_writer")
async def test_workers_refuse_excess_calls_before_sending_and_isolate_windows(
    tenant_member_native_sessions: NativeSessions,
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    actor, other = company.actors
    seen: list[str] = []
    tenant_id = company.tenant_id
    other_tool = "builtin:web_scraper"
    async with sessions.observer() as db:
        for key in (KEY, other_tool):
            db.add(ResourcePolicy(tenant_id=tenant_id, resource_key=key, max_calls_per_minute=3))
        await db.commit()

    async def run(index: int, user: UUID = actor.id, key: str = KEY) -> ToolResult:
        async def send() -> str:
            seen.append(str(index))
            return str(index)

        spec = descriptor(
            "builtin",
            key=key,
            name=key.removeprefix("builtin:"),
            source=key,
            description="검색",
            schema={"type": "object"},
            risk=builtin_tool_risk(key),
        )
        maker = sessions.first if index % 2 else sessions.second
        async with maker() as db:
            gateway = Gateway(BuiltinExecutor(spec, send), timeout_seconds=30, session=db)
            call = PreparedCall(spec, str(uuid4()), {})
            return await gateway.execute(
                ToolCallContext(tenant_id=str(tenant_id), user_id=str(user)), call
            )

    results = await asyncio.gather(*(run(index) for index in range(12)))
    assert any(r.outcome == "refused" for r in results)
    assert all(
        r.outcome == "success"
        or (r.outcome == "refused" and r.reason == "tool_rate_limited" and not r.may_have_run)
        for r in results
    )
    assert set(seen) == {r.content for r in results if r.outcome == "success"}
    async with sessions.observer() as db:
        counts = list(
            await db.scalars(
                sa.select(ToolCallWindow.calls).where(
                    ToolCallWindow.tenant_id == tenant_id,
                    ToolCallWindow.user_id == actor.id,
                    ToolCallWindow.resource_key == KEY,
                )
            )
        )
        assert max(counts) == 3 and sum(counts) == len(seen)
    assert (await run(20, other.id)).outcome == "success"
    assert (await run(21, actor.id, other_tool)).outcome == "success"


async def test_separate_worker_transactions_share_the_same_database_minute(
    tenant_member_native_sessions: NativeSessions,
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    actor = company.actors[0]
    rendezvous = asyncio.Barrier(6)

    async def dispatch(index: int) -> tuple[datetime, bool]:
        maker = sessions.first if index % 2 else sessions.second
        async with maker.begin() as db:
            minute = await db.scalar(sa.select(sa.func.date_trunc("minute", sa.func.now())))
            assert minute is not None
            await rendezvous.wait()
            return minute, await reserve_window(db, company.tenant_id, actor.id, KEY, 2)

    async with asyncio.timeout(60):
        results = await asyncio.gather(*(dispatch(i) for i in range(6)))
    assert any(not accepted for _, accepted in results)
    async with sessions.observer() as db:
        for minute in {time for time, _ in results}:
            requests = [ok for time, ok in results if time == minute]
            calls = await db.scalar(
                sa.select(ToolCallWindow.calls).where(
                    ToolCallWindow.tenant_id == company.tenant_id,
                    ToolCallWindow.user_id == actor.id,
                    ToolCallWindow.resource_key == KEY,
                    ToolCallWindow.minute == minute,
                )
            )
            assert calls == sum(requests) == min(len(requests), 2)


def _reserve_in_worker(control: Connection, tenant_id: UUID, user_id: UUID) -> None:
    async def run() -> None:
        engine = create_async_engine(_runner_dsns().async_url)
        try:
            window = sa.select(
                sa.func.date_trunc("minute", sa.func.now()), sa.func.pg_backend_pid()
            )
            async with AsyncSession(engine) as db:
                while True:
                    async with db.begin():
                        minute, backend_pid = (await db.execute(window)).one()
                        control.send((minute, os.getpid(), backend_pid))
                        if not control.recv():
                            continue
                        accepted = await reserve_window(db, tenant_id, user_id, KEY, 1)
                    control.send(accepted)
                    return
        finally:
            await engine.dispose()

    with control:
        try:
            asyncio.run(run())
        except Exception as exc:
            raise RuntimeError(f"도구 한도 예약 워커 오류 ({type(exc).__name__})") from None


@asynccontextmanager
async def _rate_worker(tenant_id: UUID, user_id: UUID) -> AsyncIterator[Connection]:
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    worker = context.Process(target=_reserve_in_worker, args=(child, tenant_id, user_id))
    with parent, child:
        await asyncio.to_thread(worker.start)
        child.close()
        try:
            yield parent
            await asyncio.to_thread(worker.join, 30)
            assert worker.exitcode == 0, "도구 한도 예약 워커가 정상 종료하지 않았습니다."
        finally:
            if worker.is_alive():
                worker.kill()
                await asyncio.to_thread(worker.join, 30)
            worker.close()


async def test_separate_worker_processes_share_one_call_in_the_same_database_minute(
    tenant_member_native_sessions: NativeSessions,
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    tenant_id, user_id = company.tenant_id, company.actors[0].id
    async with (
        _rate_worker(tenant_id, user_id) as first,
        _rate_worker(tenant_id, user_id) as second,
        asyncio.timeout(150),
    ):
        while True:
            minute, first_pid, first_session = await asyncio.to_thread(first.recv)
            other_minute, second_pid, second_session = await asyncio.to_thread(second.recv)
            assert first_pid != second_pid and os.getpid() not in (first_pid, second_pid)
            assert first_session != second_session
            same_minute = minute == other_minute
            first.send(same_minute)
            second.send(same_minute)
            if same_minute:
                break
        accepted = await asyncio.gather(
            asyncio.to_thread(first.recv), asyncio.to_thread(second.recv)
        )
        assert sorted(accepted) == [False, True], "같은 분에는 두 워커 중 하나만 예약해야 합니다."

    async with sessions.observer() as db:
        saved = await db.execute(
            sa.select(ToolCallWindow.minute, ToolCallWindow.calls).where(
                ToolCallWindow.tenant_id == tenant_id,
                ToolCallWindow.user_id == user_id,
                ToolCallWindow.resource_key == KEY,
            )
        )
        assert saved.one() == (minute, 1)


async def test_same_tool_stop_waits_for_the_first_admin_and_expires_on_release(
    tenant_member_native_sessions: NativeSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    url = "/api/emergency-stops"
    query = {"tenant_id": str(company.tenant_id), "resource_key": KEY}
    payload = {"scope_type": "tool", "resource_key": KEY, "reason": "점검"}
    first_ready, second_started, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    current = emergency._current_tool_stop
    pids: list[int] = []

    async def hold_first(
        db: AsyncSession, tenant_id: UUID, scope_id: UUID, key: str, if_match: str | None
    ) -> EmergencyStop | None:
        pid = await db.scalar(sa.select(sa.func.pg_backend_pid()))
        assert isinstance(pid, int)
        first = not pids
        pids.append(pid)
        if not first:
            second_started.set()
        row = await current(db, tenant_id, scope_id, key, if_match)
        if first:
            first_ready.set()
            await finish.wait()
        return row

    async with native_clients(sessions) as clients:
        csrf = [
            {"X-CSRF-Token": await login(client, actor)}
            for client, actor in zip(clients, company.actors, strict=True)
        ]
        reads = [await client.get(url, params=query) for client in clients]
        version = reads[0].headers["etag"]
        assert reads[1].headers["etag"] == version
        with monkeypatch.context() as patch:
            patch.setattr(emergency, "_current_tool_stop", hold_first)
            async with asyncio.timeout(60), asyncio.TaskGroup() as group:
                first = group.create_task(
                    clients[0].post(url, headers={**csrf[0], "If-Match": version}, json=payload)
                )
                await first_ready.wait()
                second = group.create_task(
                    clients[1].post(
                        url,
                        headers={**csrf[1], "If-Match": version},
                        json={**payload, "reason": "두 번째 요청"},
                    )
                )
                try:
                    await second_started.wait()
                    async with sessions.observer() as observer:
                        while not await observer.scalar(
                            sa.text("SELECT :first = ANY(pg_blocking_pids(:second))"),
                            {"first": pids[0], "second": pids[1]},
                        ):
                            if second.done():
                                pytest.fail(
                                    "두 번째 중지가 먼저 접수한 트랜잭션을 기다리지 않았습니다."
                                )
                finally:
                    finish.set()
        created, repeated = first.result(), second.result()
        assert created.status_code == repeated.status_code == 201
        stop = created.json()
        assert repeated.json()["id"] == stop["id"]
        assert repeated.json()["reason"] == payload["reason"]
        assert repeated.headers["etag"] == created.headers["etag"] != version

        released = await clients[1].post(
            f"{url}/{stop['id']}/release", headers=csrf[1], json={"reason": "완료"}
        )
        assert released.status_code == 200, released.text
        stale = await clients[0].post(url, headers={**csrf[0], "If-Match": version}, json=payload)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
        latest = await clients[0].get(url, params=query)
        assert latest.json()["items"] == []
        assert latest.headers["etag"] == released.headers["etag"] != version
        again = await clients[0].post(
            url, headers={**csrf[0], "If-Match": latest.headers["etag"]}, json=payload
        )
        assert again.status_code == 201 and again.json()["id"] != stop["id"]

    async with sessions.observer() as db:
        active = await db.scalars(
            sa.select(EmergencyStop.id).where(
                EmergencyStop.tenant_id == company.tenant_id,
                EmergencyStop.resource_key == KEY,
                EmergencyStop.status == "active",
            )
        )
        assert str(active.one()) == again.json()["id"]
        events = await db.scalars(
            sa.select(AuditEvent).where(
                AuditEvent.tenant_id == company.tenant_id,
                AuditEvent.target_id == stop["scope_id"],
                AuditEvent.action.in_(["emergency_stop.apply", "emergency_stop.release"]),
            )
        )
        assert sorted((row.action, row.actor_user_id) for row in events) == [
            ("emergency_stop.apply", company.actors[0].id),
            ("emergency_stop.apply", company.actors[0].id),
            ("emergency_stop.release", company.actors[1].id),
        ]


async def test_cleaner_keeps_current_and_other_tenant_windows(
    tenant_member_native_sessions: NativeSessions,
) -> None:
    sessions = tenant_member_native_sessions
    first, second = await seed_admin_race(sessions), await seed_admin_race(sessions)
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    stale = now - timedelta(days=1, minutes=1)
    async with sessions.observer() as db:
        for company in (first, second):
            for minute in (stale, now):
                db.add(
                    ToolCallWindow(
                        tenant_id=company.tenant_id,
                        user_id=company.actors[0].id,
                        minute=minute,
                        resource_key=KEY,
                        calls=2,
                    )
                )
        await db.commit()
        assert await purge_tool_windows(db, now, tenant_id=first.tenant_id) == 1
        assert set(
            await db.scalars(
                sa.select(ToolCallWindow.tenant_id).where(
                    ToolCallWindow.minute == stale,
                    ToolCallWindow.tenant_id.in_([first.tenant_id, second.tenant_id]),
                )
            )
        ) == {second.tenant_id}
        assert (
            await db.scalar(
                sa.select(ToolCallWindow.calls).where(
                    ToolCallWindow.tenant_id == first.tenant_id, ToolCallWindow.minute == now
                )
            )
            == 2
        )


def test_schema_roundtrip_and_app_role_sees_own_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    revision = ScriptDirectory.from_config(
        alembic_config(sa.engine.URL.create("postgresql"))
    ).get_revision(REVISION)
    assert revision and isinstance(revision.down_revision, str)
    before = revision.down_revision
    with rls_lab(revision=before) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        command.upgrade(config, REVISION)
        command.downgrade(config, before)
        command.upgrade(config, REVISION)
        actor = sa.create_engine(lab.app_url)
        try:
            for company in (lab.tenant_a, lab.tenant_b):
                with actor.begin() as db:
                    db.execute(
                        sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                        {"tenant": str(company)},
                    )
                    db.execute(
                        sa.insert(ToolCallWindow).values(
                            tenant_id=company,
                            user_id=uuid4(),
                            resource_key=KEY,
                            calls=1,
                            minute=datetime.now(UTC),
                        )
                    )
                    assert db.scalars(sa.select(ToolCallWindow.tenant_id)).all() == [company]
        finally:
            actor.dispose()
