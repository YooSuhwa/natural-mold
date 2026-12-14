"""Cross-process settlement, replay, failure and tenant visibility on disposable PostgreSQL."""

import asyncio
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
from app.agent_runtime import agent_stream_runner
from app.agent_runtime.runtime.usage_guard import UsageLimitGuardMiddleware
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.org_context import OrgContext
from app.config import settings
from app.database import SessionTenant, session_tenant, tenant_session
from app.exceptions import AppError
from app.hooks import HookRegistry, SpendHook
from app.hooks.builtin import spend_hook
from app.models.organization import Organization, OrganizationMember, TenantMember
from app.models.spend_event import SpendEvent
from app.models.user import User
from app.services import spend_flush
from app.services.spend_upsert import AXES
from app.services.spend_writer import DailySpendUpdateQueue, SpendEntry
from app.services.usage_aggregate import get_daily_spend
from app.services.usage_service import get_agent_usage
from app.tenancy import limit_alerts, limits
from app.tenancy.attribution import RunAttribution
from tests.authz.i06_rls_lab import BACKEND, RlsLab, async_url, rls_lab
from tests.authz.test_h06_in_run_stop import FakeToolBindingChatModel
from tests.conftest import make_agent, make_model


async def _company(db: AsyncSession, tenant: UUID) -> SpendEntry:
    org, user = uuid4(), uuid4()
    db.add(Organization(id=org, tenant_id=tenant, name="Fixture", slug=org.hex))
    db.add(User(id=user, email=f"{user}@example.test", name="Member"))
    await db.flush()
    db.add(TenantMember(tenant_id=tenant, user_id=user))
    db.add(OrganizationMember(tenant_id=tenant, org_id=org, user_id=user))
    model = await make_model(db, tenant_id=tenant, model_name=org.hex)
    agent = await make_agent(db, user_id=user, model_id=model.id, tenant_id=tenant, org_id=org)
    return SpendEntry(
        datetime.now(UTC).date(),
        user,
        3,
        2,
        Decimal("0.25000001"),
        agent_id=agent.id,
        model_id=model.id,
        org_id=org,
        tenant_id=tenant,
    )


def _process(url: str, entries: list[SpendEntry], gate: Any, crash: bool) -> None:
    async def run() -> None:
        settings.db_rls_enabled = True
        engine = create_async_engine(url)
        writer = DailySpendUpdateQueue(max_queue_size=1)
        writer._session_factory = async_sessionmaker(engine, expire_on_commit=False)
        if crash:
            for entry in entries:
                await writer.add(entry)
            os._exit(23)
        gate.wait(timeout=30)
        await writer.recover()
        await writer._flush_batch(entries)
        await engine.dispose()

    asyncio.run(run())


async def _verify(
    sessions: async_sessionmaker[AsyncSession], who: SpendEntry, expected: list[SpendEntry]
) -> None:
    async with tenant_session(SessionTenant(who.tenant_id), maker=sessions) as db:
        for table, column in AXES:
            rows = list(await db.scalars(select(table)))
            if not expected:
                assert not rows
                continue
            [row] = rows
            assert row.tenant_id == who.tenant_id and row.org_id == who.org_id
            assert getattr(row, column) == getattr(who, column)
            assert (
                row.request_count,
                row.total_tokens_in,
                row.total_tokens_out,
                row.total_cost_usd,
            ) == (
                len(expected),
                sum(e.tokens_in for e in expected),
                sum(e.tokens_out for e in expected),
                sum(e.cost_usd for e in expected),
            )
        assert who.user_id and who.org_id and who.agent_id
        for caller in (None, who.user_id, uuid4()):
            summary = await get_agent_usage(db, who.agent_id, caller_user_id=caller)
            visible = expected if caller in (None, who.user_id) else []
            assert summary["total_tokens"] == sum(e.tokens_in + e.tokens_out for e in visible)
            assert Decimal(str(summary["estimated_cost_usd"])) == sum(e.cost_usd for e in visible)
        for kind in ("agent", "model"):
            records = await get_daily_spend(
                db,
                user_id=who.user_id,
                context=OrgContext(tenant_id=who.tenant_id, user_id=who.user_id, org_id=who.org_id),
                target_kind=kind,
                group_by="target",
                from_date=who.date,
                to_date=who.date,
            )
            if expected:
                [record] = records
                assert record["target_id"] == str(getattr(who, f"{kind}_id"))
                assert record["request_count"] == len(expected)
                assert Decimal(str(record["total_cost_usd"])) == sum(e.cost_usd for e in expected)
            else:
                assert records == []
        events = list(await db.scalars(select(SpendEvent)))
        assert events and {e.tenant_id for e in events} == {who.tenant_id}
        assert {e.event_id for e in events if e.settled_at} == {e.event_id for e in expected}
        assert all((e.payload is None) == (e.settled_at is not None) for e in events)


async def _admission(
    sessions: async_sessionmaker[AsyncSession], who: SpendEntry, cap: str, blocked: bool
) -> None:
    assert who.agent_id and who.user_id and who.org_id
    actor = RunAttribution(
        tenant_id=who.tenant_id,
        org_id=who.org_id,
        run_source="CHAT",
        invoker_type="user",
        caller_user_id=who.user_id,
        actor_agent_id=who.agent_id,
        resource_owner_user_id=who.user_id,
        on_behalf_of_user_id=who.user_id,
        credential_subject_user_id=who.user_id,
    )
    scope = SessionTenant(who.tenant_id, user_id=who.user_id)
    async with tenant_session(scope, maker=sessions) as db:
        member = await db.get_one(OrganizationMember, (who.org_id, who.user_id))
        member.weekly_spend_limit = Decimal(cap)
        await db.commit()
        await limits.admit_run(db, actor, enforce=False)
        if blocked:
            with pytest.raises(AppError) as error:
                await limits.admit_run(db, actor, enforce=True)
            assert (error.value.status, error.value.code) == (429, "quota_exceeded")
            details = error.value.details or {}
            assert details["scope"] == "user" and Decimal(str(details["used"])) == Decimal(cap)
        else:
            await limits.admit_run(db, actor, enforce=True)
    guard = UsageLimitGuardMiddleware(
        limits.subject_of(actor), sessions=lambda: tenant_session(scope, maker=sessions)
    )
    model = FakeToolBindingChatModel(responses=[AIMessage("ok")])
    graph = create_agent(model, middleware=[guard])
    result = await graph.ainvoke({"messages": [HumanMessage("continue")]})
    assert model.calls == (0 if blocked else 1)
    if blocked:
        stop = result["messages"][-1].additional_kwargs["moldy_stop"]
        assert stop["blocking_reasons"] == ["week"] and "used" not in stop


def _migrate(lab: RlsLab, revision: str) -> None:
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    config.attributes["database_url"] = async_url(lab.admin_url)
    with ThreadPoolExecutor(1) as pool:
        pool.submit(
            command.upgrade if revision == "head" else command.downgrade, config, revision
        ).result()


async def test_spend_delivery_across_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    with rls_lab() as lab:
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(app, expire_on_commit=False)
        ctx = multiprocessing.get_context("spawn")
        gate = ctx.Barrier(2)
        children = []
        try:
            async with AsyncSession(admin) as db:
                a = await _company(db, lab.tenant_a)
                b = replace(
                    await _company(db, lab.tenant_b),
                    event_id=a.event_id,
                    tokens_in=11,
                    tokens_out=4,
                    cost_usd=Decimal("0.75"),
                )
                await db.commit()
            calls = [a, b, replace(a, event_id=uuid4())]

            def worker(entries: list[SpendEntry], crash: bool = False) -> Any:
                proc = ctx.Process(
                    target=_process, args=(async_url(lab.app_url), entries, gate, crash)
                )
                proc.start()
                children.append(proc)
                return proc

            producer = worker(calls, True)
            await asyncio.to_thread(producer.join, 45)
            assert producer.exitcode == 23
            await _verify(sessions, a, [])
            await _verify(sessions, b, [])
            with pytest.raises(RuntimeError, match="Drain pending"):
                _migrate(lab, "i109_oidc_logout")
            q = DailySpendUpdateQueue()
            q._session_factory = sessions
            original = spend_flush.upsert_axis

            async def fault(db: AsyncSession, table: Any, column: str, buckets: Any) -> None:
                await original(db, table, column, buckets)
                if session_tenant(db) == b.tenant_id and column == "agent_id":
                    raise RuntimeError("rollback B")

            with monkeypatch.context() as patch:
                patch.setattr(spend_flush, "upsert_axis", fault)
                with pytest.raises(RuntimeError, match="rollback B"):
                    await q._flush_batch(calls)
                for _ in range(3):
                    await q.recover()
                    await _verify(sessions, a, [a, calls[2]])
                    await _verify(sessions, b, [])
            third = replace(a, event_id=uuid4(), tokens_in=7, cost_usd=Decimal("1.25"))
            fourth = replace(b, event_id=uuid4(), tokens_out=6, cost_usd=Decimal("2.25"))
            workers = [worker([*calls, extra]) for extra in (third, fourth)]
            for proc in workers:
                await asyncio.to_thread(proc.join, 60)
                assert proc.exitcode == 0

            await _verify(sessions, a, [a, calls[2], third])
            await _verify(sessions, b, [b, fourth])

            class LostAck(AsyncSession):
                async def commit(self) -> None:
                    await super().commit()
                    raise ConnectionError("response lost")

            extra = replace(a, event_id=uuid4(), cost_usd=Decimal("0.125"))
            with pytest.raises(ConnectionError, match="response lost"):
                await spend_flush.flush_by_tenant([extra], async_sessionmaker(app, class_=LostAck))
            await q._flush_batch([*calls, third, fourth, extra])
            await _verify(sessions, a, [a, calls[2], third, extra])
            await _verify(sessions, b, [b, fourth])
            monkeypatch.setattr(limit_alerts, "async_session", sessions)
            await _admission(sessions, a, "1.87500002", True)
            await _admission(sessions, b, "4", False)
            async with AsyncSession(admin) as db:
                rows = await db.execute(select(SpendEvent.__table__))
                backup = [dict(row) for row in rows.mappings()]
                assert len(backup) == 6
            await admin.dispose()
            await app.dispose()
            _migrate(lab, "i109_oidc_logout")
            _migrate(lab, "head")
            async with AsyncSession(admin) as db:
                assert await db.scalar(text("SELECT sum(request_count) FROM daily_spend_user")) == 6
                assert await db.scalar(text("SELECT count(*) FROM spend_events")) == 0
                await db.execute(insert(SpendEvent).execution_options(render_nulls=True), backup)
                await db.commit()
            await q._flush_batch([*calls, third, fourth, extra])
            await _verify(sessions, a, [a, calls[2], third, extra])
            await _verify(sessions, b, [b, fourth])
        finally:
            for proc in children:
                if proc.is_alive():
                    proc.terminate()
                proc.join()
            await app.dispose()
            await admin.dispose()


def _exit_inside_tool(url: str, entry: SpendEntry) -> None:
    async def run() -> None:
        settings.db_rls_enabled = True
        engine = create_async_engine(url)
        writer = DailySpendUpdateQueue()
        writer._session_factory = async_sessionmaker(engine, expire_on_commit=False)
        registry = HookRegistry()
        registry.register(SpendHook())

        @tool
        async def terminate() -> str:
            """Simulate losing the worker before its terminal hook."""
            os._exit(31)

        model = FakeToolBindingChatModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[{"name": "terminate", "args": {}, "id": "exit"}],
                    usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
                )
            ]
        )

        async def prepare(*args: Any, **kwargs: Any) -> tuple[Any, list[Any], dict[str, Any]]:
            return create_agent(model, tools=[terminate]), [HumanMessage("run")], {}

        assert entry.user_id and entry.org_id
        config = AgentConfig(
            "test",
            "metered",
            None,
            None,
            "",
            [],
            "interrupted",
            org_context=OrgContext(
                tenant_id=entry.tenant_id, org_id=entry.org_id, user_id=entry.user_id
            ),
            agent_id=str(entry.agent_id),
            user_id=str(entry.user_id),
            model_id=str(entry.model_id),
            cost_per_input_token=0.05,
            cost_per_output_token=0.05,
        )
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(spend_hook, "spend_queue", writer)
            patch.setattr(agent_stream_runner, "hooks", registry)
            patch.setattr(agent_stream_runner, "_prepare_agent", prepare)
            await agent_stream_runner.execute_agent_invoke(config, [])

    asyncio.run(run())


async def test_worker_dies_inside_first_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    with rls_lab() as lab:
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(app, expire_on_commit=False)
        try:
            async with AsyncSession(admin) as db:
                call = await _company(db, lab.tenant_a)
                await db.commit()
            proc = multiprocessing.get_context("spawn").Process(
                target=_exit_inside_tool, args=(async_url(lab.app_url), call)
            )
            proc.start()
            try:
                await asyncio.to_thread(proc.join, 45)
                assert proc.exitcode == 31
            finally:
                if proc.is_alive():
                    proc.terminate()
                proc.join()
            async with tenant_session(SessionTenant(call.tenant_id), maker=sessions) as db:
                [event] = list(await db.scalars(select(SpendEvent)))
                assert event.settled_at is None
                expected = replace(call, event_id=event.event_id, cost_usd=Decimal("0.25"))
            q = DailySpendUpdateQueue()
            q._session_factory = sessions
            await q.recover()
            await q.recover()
            await _verify(sessions, call, [expected])
        finally:
            await app.dispose()
            await admin.dispose()


def _interrupt_before_commit(
    root: Path, entry: SpendEntry, mode: str, ready: Any, release: Any, mirror: Path | None
) -> None:
    from app.agent_runtime.runtime_config import PreparedRunBinding
    from app.agent_runtime.runtime_hydration_guard import post_marker_execution
    from app.hooks.base import ModelCharge
    from app.services import spend_writer
    from app.services.prepared_run_accounting import prepared_measurements

    def crash() -> None:
        ready.set()
        assert release.wait(30)
        os._exit(32)

    async def run() -> None:
        q = DailySpendUpdateQueue()
        q.journal_dir = root
        q.replica_dir = mirror
        if mode == "collector":
            with spend_writer.collect_run_spend(entry.tenant_id, []):
                await q.add(entry)
                crash()
        elif mode == "prepared":
            assert entry.user_id and entry.agent_id and entry.org_id
            binding = PreparedRunBinding(
                entry.tenant_id,
                entry.org_id,
                entry.user_id,
                entry.agent_id,
                uuid4(),
                uuid4(),
                "prepared",
            )
            cfg = AgentConfig(
                "test",
                "priced",
                None,
                None,
                "",
                [],
                "prepared",
                org_context=OrgContext(
                    tenant_id=entry.tenant_id, org_id=entry.org_id, user_id=entry.user_id
                ),
                user_id=str(entry.user_id),
                agent_id=str(entry.agent_id),
                model_id=str(entry.model_id),
            )
            call = ModelCharge(
                entry.event_id,
                entry.tokens_in,
                entry.tokens_out,
                float(entry.cost_usd),
                entry.model_id,
                entry.date,
            )
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(spend_hook, "spend_queue", q)
                with (
                    prepared_measurements(cfg, binding) as usage,
                    post_marker_execution(str(binding.run_id)),
                ):
                    await usage.preserve(call)
                    crash()
        else:
            attempts = 0

            async def offline(*args: object) -> None:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise ConnectionError("connection lost")
                crash()

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(spend_writer, "stage", offline)
                await q.add(entry)

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["disconnected", "collector", "prepared"])
@pytest.mark.parametrize("replica_only", [False, True])
async def test_loss_before_first_postgres_write(
    mode: str, replica_only: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with rls_lab() as lab:
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(app, expire_on_commit=False)
        try:
            async with AsyncSession(admin) as db:
                entry = await _company(db, lab.tenant_a)
                await db.commit()
            ctx = multiprocessing.get_context("spawn")
            ready, release = ctx.Event(), ctx.Event()
            primary = tmp_path / "primary"
            replica = tmp_path / "replica" if replica_only else None
            proc = ctx.Process(
                target=_interrupt_before_commit,
                args=(primary, entry, mode, ready, release, replica),
            )
            q = DailySpendUpdateQueue()
            q.journal_dir = replica or primary
            q._session_factory = sessions
            proc.start()
            try:
                assert await asyncio.to_thread(ready.wait, 45)
                await q.recover()
                async with AsyncSession(admin) as db:
                    assert await db.scalar(text("SELECT count(*) FROM spend_events")) == 0
                    assert await db.scalar(text("SELECT count(*) FROM daily_spend_user")) == 0
                release.set()
                await asyncio.to_thread(proc.join, 45)
                assert proc.exitcode == 32
                if replica_only:
                    # A replacement host cannot see the producer's disk or its files.
                    primary.rename(tmp_path / "lost")
                    assert replica and list(replica.glob("charge-*.spend"))
            finally:
                release.set()
                if proc.is_alive():
                    proc.terminate()
                proc.join()
            await q.recover()
            await q.recover()
            await _verify(sessions, entry, [entry])
        finally:
            await app.dispose()
            await admin.dispose()
