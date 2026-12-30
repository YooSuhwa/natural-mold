"""A schedule's stop request on PostgreSQL: company isolation and an edit during the run."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.agent_runtime import schedule_stop
from app.authz.org_context import OrgContext
from app.config import settings
from app.database import SessionTenant, ShieldedAsyncSession, tenant_session
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.services.trigger_schedule_service import finish_trigger_run, start_trigger_run
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor

pytestmark = pytest.mark.integration

CONDITION = "지난 티켓이 모두 지워지면"


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


class Firing:
    def __init__(self, engine: AsyncEngine, context: OrgContext, trigger_id: UUID) -> None:
        self.engine, self.context, self.trigger_id = engine, context, trigger_id
        self.maker = async_sessionmaker(engine, class_=ShieldedAsyncSession, expire_on_commit=False)
        self.run_id = uuid4()

    def session(self, context: OrgContext | None = None):  # noqa: ANN201
        return tenant_session(context or self.context, maker=self.maker)

    async def ask(self, context: OrgContext) -> str:
        stop = schedule_stop.ScheduleStop(self.run_id, CONDITION)
        return await schedule_stop.tool(stop, context).ainvoke({"reason": "3건을 지웠습니다."})

    async def stored(self) -> tuple[str, str | None]:
        async with self.session() as db:
            row = await db.get_one(AgentTrigger, self.trigger_id)
            return row.status, row.stop_reason


@pytest.fixture
async def firing(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Firing]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    trigger_id = uuid4()
    with lab.admin.begin() as db:
        tenant, org, owner, agent = _actor(db, lab.tenant_a)
        db.execute(
            sa.insert(AgentTrigger).values(
                id=trigger_id,
                tenant_id=tenant,
                org_id=org,
                user_id=owner,
                agent_id=agent,
                name="티켓 정리",
                trigger_type="interval",
                schedule_config={"interval_minutes": 60},
                input_message="지난 티켓을 지워 주세요.",
                stop_condition=CONDITION,
            )
        )
    engine = create_async_engine(async_url(lab.app_url))
    out = Firing(engine, OrgContext(org, tenant, owner), trigger_id)
    monkeypatch.setattr(schedule_stop, "async_session", out.maker)
    async with out.session() as db:
        trigger = await db.get_one(AgentTrigger, trigger_id)
        await start_trigger_run(db, trigger, firing_id=out.run_id)
        await db.commit()
    yield out
    await engine.dispose()


async def _finish(firing: Firing, loaded: asyncio.Event, edited: asyncio.Event) -> None:
    async with firing.session() as db:
        trigger = await db.get_one(AgentTrigger, firing.trigger_id)
        run = await db.get_one(AgentTriggerRun, firing.run_id)
        await db.commit()
        loaded.set()
        await edited.wait()
        await finish_trigger_run(db, trigger=trigger, run=run, conversation=None, status="success")


async def _waits_for_a_lock(lab: RlsLab) -> None:
    waiting = sa.text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(30):
        while True:
            with lab.admin.connect() as db:
                if db.scalar(waiting):
                    return
            await asyncio.sleep(0.02)


async def test_only_its_own_company_can_ask_for_the_stop(lab: RlsLab, firing: Firing) -> None:
    other = OrgContext(uuid4(), lab.tenant_b, uuid4())
    assert "이미 끝난 실행" in await firing.ask(other)
    assert "일시정지" in await firing.ask(firing.context)
    ready = asyncio.Event()
    ready.set()
    await _finish(firing, asyncio.Event(), ready)
    assert await firing.stored() == ("paused", "3건을 지웠습니다.")


async def test_an_edit_still_being_saved_when_the_run_ends_wins(
    lab: RlsLab, firing: Firing
) -> None:
    await firing.ask(firing.context)
    loaded, edited = asyncio.Event(), asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        ending = tasks.create_task(_finish(firing, loaded, edited))
        await loaded.wait()
        async with tenant_session(
            SessionTenant(firing.context.tenant_id, firing.context.user_id), maker=firing.maker
        ) as owner:
            row = await owner.get_one(AgentTrigger, firing.trigger_id)
            row.stop_condition = "티켓이 100건을 넘으면"
            await owner.flush()
            edited.set()
            await _waits_for_a_lock(lab)
            assert not ending.done()
            await owner.commit()
    assert await firing.stored() == ("active", None)
