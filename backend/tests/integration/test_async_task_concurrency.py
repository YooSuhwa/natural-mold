"""Concurrent agent task calls on ordinary, independently scoped PostgreSQL connections."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent_runtime.runtime_config import AsyncSubagentTarget
from app.async_tasks import results, service
from app.async_tasks.service import TaskRefused, TaskScope
from app.config import settings
from app.database import ShieldedAsyncSession, tenant_session
from app.models.independent_chat_job import IndependentChatJob
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.feature_setting_helpers import company_allows_independent_work
from tests.integration.test_independent_chat_job_idempotency import _accepted_parent

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@dataclass
class Family:
    sessions: async_sessionmaker[AsyncSession]
    scope: TaskScope
    target: AsyncSubagentTarget


@pytest.fixture
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


@pytest.fixture
async def family(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Family]:
    admin = create_async_engine(async_url(lab.admin_url))
    app = create_async_engine(async_url(lab.app_url))
    sessions = async_sessionmaker(app, class_=ShieldedAsyncSession, expire_on_commit=False)
    for flag in (
        "inbox_agent_sources_enabled",
        "independent_chat_jobs_enabled",
        "chat_work_notifications_enabled",
        "db_rls_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(service, "async_session", sessions)
    monkeypatch.setattr(results, "async_session", sessions)
    try:
        ctx, room, run, target = await _accepted_parent(
            async_sessionmaker(admin, expire_on_commit=False)
        )
        yield Family(
            sessions,
            TaskScope(ctx, room, run),
            AsyncSubagentTarget(str(target), "researcher", "Research"),
        )
    finally:
        await app.dispose()
        await admin.dispose()


async def test_parallel_tool_calls_share_the_conversation_task_limit(family: Family) -> None:
    barrier = asyncio.Barrier(6)

    async def start(call: str) -> UUID | None:
        async with tenant_session(family.scope.context, maker=family.sessions) as db:
            await barrier.wait()
            try:
                task, _ = await service.start_task(
                    db, family.scope, family.target, "Research", call
                )
            except TaskRefused as exc:
                assert "limit" in str(exc)
                return None
            await db.commit()
            return task.job.id

    async with asyncio.timeout(30):
        launched = await asyncio.gather(*(start(str(i)) for i in range(6)))
    async with tenant_session(family.scope.context, maker=family.sessions) as db:
        rows = list(
            await db.scalars(
                select(IndependentChatJob).where(
                    IndependentChatJob.parent_conversation_id == family.scope.conversation_id
                )
            )
        )
        assert len(rows) == 3, [str(row.id) for row in rows]
        assert {row.id for row in rows} == {ident for ident in launched if ident}
        first = rows[0]
        replay, created = await service.start_task(
            db, family.scope, family.target, "Research", str(first.tool_call_id)
        )
        assert replay.job.id == first.id and not created
