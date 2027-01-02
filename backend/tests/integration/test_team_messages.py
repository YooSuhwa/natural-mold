import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.org_context import OrgContext
from app.chat_recovery import fence
from app.config import settings
from app.database import tenant_session
from app.models.execution_contract import Participant
from app.models.team import Message, Task, Team, TeamSetting
from app.services import conversation_run_queue_service as queue
from app.services.conversation_run_state import transition_run
from app.services.execution_contract.identity import ContractError
from app.team.messages import send
from tests.integration.test_execution_contract import (
    engines as engines,
)
from tests.integration.test_execution_contract import (
    isolated_urls as isolated_urls,
)
from tests.integration.test_execution_contract import (
    seed_chat,
)
from tests.test_team_messages import members

pytestmark = pytest.mark.integration


async def _batch_team(engines, monkeypatch):
    from decimal import Decimal

    from app.models.agent import Agent
    from app.models.model import Model

    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100"))
    admin, app = engines
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with AsyncSession(admin) as db:
        cid, aid = await seed_chat(db, ctx)
        agent = await db.get_one(Agent, aid)
        model = await db.get_one(Model, agent.model_id)
        model.context_window, model.max_output_tokens = 32000, 100
        model.cost_per_input_token = model.cost_per_output_token = Decimal("0.0001")
        await db.commit()
    root, *children = await _start(sessions, ctx, cid, 7)
    return sessions, root, children


async def test_concurrent_questions_and_rls(engines, monkeypatch):
    admin, _ = engines
    sessions, root, children = await _batch_team(engines, monkeypatch)
    ctx = root.fence.tenant
    limit = asyncio.Semaphore(2)

    async def submit(i):
        async with limit, tenant_session(ctx, maker=sessions) as db:
            row = await send(
                db,
                children[i % 7],
                str(i),
                "question" if i == 0 else "share",
                f"본문 {i}",
                to=root.task_id,
            )
            await db.commit()
            return row.id

    ids = await asyncio.wait_for(asyncio.gather(*(submit(i) for i in [0, 0, *range(1, 40)])), 60)
    assert len(set(ids)) == 40 and ids[0] == ids[1]

    await _consume_batch(sessions, root, ids, monkeypatch)
    async with admin.connect() as connection:
        await connection.run_sync(_check_downgrade, ctx.tenant_id)
        await connection.rollback()

    async def reply(key):
        async with tenant_session(ctx, maker=sessions) as db:
            try:
                await send(db, root, key, "reply", key, question_id=ids[0])
                await db.commit()
                return True
            except ContractError as exc:
                assert str(exc) == "team_unavailable"
                return False

    assert sum(await asyncio.gather(reply("one"), reply("two"))) == 1
    async with tenant_session(ctx, maker=sessions) as db:
        assert (
            await db.scalars(select(Message.sequence).order_by(Message.sequence))
        ).all() == list(range(1, 42))
        assert await db.scalar(select(func.count()).select_from(Task)) == 8
        assert await db.scalar(select(Team.held_replies)) == 0
    for other in [
        OrgContext(ctx.org_id, uuid4(), ctx.user_id),
        OrgContext(uuid4(), ctx.tenant_id, ctx.user_id),
    ]:
        async with tenant_session(other, maker=sessions) as db:
            for table in [Team, Task, TeamSetting, Message]:
                assert await db.scalar(select(func.count()).select_from(table)) == 0


async def _consume_batch(sessions, root, messages, monkeypatch, *, count=40):
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.team.live import TeamModelMiddleware
    from app.tenancy.checkpoint_audit import run_configurable

    seen = []

    class Model(FakeMessagesListChatModel):
        def _generate(self, messages, *args, **kwargs):
            seen.append([str(m.content) for m in messages if isinstance(m, HumanMessage)])
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr(fence, "async_session", sessions)
    token = root.fence
    agent = create_agent(
        Model(responses=[AIMessage("수신", id="first"), AIMessage("검토", id="second")]),
        middleware=[TeamModelMiddleware()],
        checkpointer=InMemorySaver(),
    )
    config = run_configurable(str(token.conversation_id), token.run_id, token.tenant.tenant_id)
    with fence.run_fence_scope(token):
        for text in ("수집", "확인"):
            await agent.ainvoke(
                {"messages": [HumanMessage(text)]},
                {"configurable": config},
                durability="sync",
            )
    async with tenant_session(token.tenant, maker=sessions) as db:
        rows = list(await db.scalars(select(Message).order_by(Message.sequence)))
        assert {m.id for m in rows} == set(messages)
        assert len(rows) == count and len(seen) == 2 and len(seen[0]) == count + 1
        assert all(str(m.id) in text for m, text in zip(rows, seen[0][1:], strict=True))
        assert seen[1] == [*seen[0], "확인"]
        assert all(m.state == "consumed" and m.read_at and m.consuming_checkpoint for m in rows)
        assert all(m.model_output_id == "first" and m.model_event_id for m in rows)
        assert len({m.model_event_id for m in rows}) == 1
        from decimal import Decimal

        from app.models.execution_contract import Reservation
        from app.models.team import Delivery

        hold = (await db.scalars(select(Reservation))).one()
        assert hold.max_amount == Decimal("3.21")
        delivery = (await db.scalars(select(Delivery))).one()
        assert delivery.reservation_id == hold.reservation_id
        assert delivery.state == "consumed" and not delivery.active


async def _start(sessions, ctx, cid, count):
    async with tenant_session(ctx, maker=sessions) as db:
        await queue.enqueue_input(
            db,
            conversation_id=cid,
            context=ctx,
            client_request_id="first",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "team"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        await db.commit()
        start = await queue.claim_next_input(db, conversation_id=cid, context=ctx)
        assert start
        run = start.run
        await transition_run(db, run, "running", worker_instance_id="worker")
        token = fence.claim_run_owner(run, "worker")
        await db.commit()
        actor = (await db.scalars(select(Participant).filter_by(run_id=run.id))).one()
        return await members(db, run, actor, token, count)


@pytest.mark.usefixtures("quoted_team_budget")
@pytest.mark.parametrize("same_org", [True, False])
async def test_team_race_releases_company_budget_only_after_cancellation(
    engines, monkeypatch, same_org
):
    from datetime import UTC, datetime
    from decimal import Decimal

    from app.models.agent import Agent
    from app.models.conversation import Conversation
    from app.models.conversation_run import ConversationRun
    from app.models.execution_contract import Reservation
    from app.models.organization import Organization, OrganizationMember
    from app.services.execution_contract.budget import Quote
    from app.team.delivery import prepare

    admin, app = engines
    a = OrgContext(uuid4(), uuid4(), uuid4())
    b = a if same_org else OrgContext(uuid4(), a.tenant_id, a.user_id)
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {a.tenant_id: [a.org_id, b.org_id]})
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        ca, agent = await seed_chat(db, a)
        if not same_org:
            db.add(
                Organization(id=b.org_id, tenant_id=b.tenant_id, name="second", slug=b.org_id.hex)
            )
            await db.flush()
            db.add(OrganizationMember(org_id=b.org_id, tenant_id=b.tenant_id, user_id=b.user_id))
            await db.flush()
        source = await db.get_one(Agent, agent)
        other = Agent(
            tenant_id=b.tenant_id,
            org_id=b.org_id,
            user_id=b.user_id,
            name="second",
            model_id=source.model_id,
            system_prompt="compare",
        )
        db.add(other)
        await db.flush()
        cb = Conversation(
            agent_id=other.id,
            tenant_id=b.tenant_id,
            org_id=b.org_id,
            user_id=b.user_id,
            title="second",
            agent_name_snapshot="second",
            last_activity_at=datetime.now(UTC),
        )
        db.add(cb)
        await db.commit()

    requests = []
    for ctx, cid in [(a, ca), (b, cb.id)]:
        root, child = await _start(sessions, ctx, cid, 1)
        async with tenant_session(ctx, maker=sessions) as db:
            m = await send(db, child, "question", "question", "집계 기준?", to=root.task_id)
            await db.commit()
            requests.append((ctx, root, m.id))

    barrier = asyncio.Barrier(2)
    quote = Quote(Decimal(70), "v1", "fixture")

    async def attempt(ctx, root, mid):
        async with tenant_session(ctx, maker=sessions) as db:
            await barrier.wait()
            try:
                hold = await prepare(db, root, mid, quote)
                await db.commit()
                return hold.reservation_id
            except ContractError as exc:
                assert exc.code == "budget_exceeded"
                return None

    won = await asyncio.wait_for(asyncio.gather(*(attempt(*r) for r in requests)), timeout=45)
    assert won.count(None) == 1
    winner = 1 - won.index(None)
    ctx, root, _ = requests[winner]
    async with tenant_session(ctx, maker=sessions) as db:
        hold = await db.get_one(Reservation, won[winner])
        assert hold.state == "reserved" and hold.max_amount == Decimal(70)
        run = await db.get_one(ConversationRun, root.fence.run_id, with_for_update=True)
        await transition_run(db, run, "canceling")
        await transition_run(db, run, "canceled", cancellation_ack_worker_id="worker")
        await db.commit()
        await db.refresh(hold)
        assert hold.state == "released"

    ctx, root, mid = requests[1 - winner]
    async with tenant_session(ctx, maker=sessions) as db:
        replacement = await prepare(db, root, mid, quote)
        await db.commit()
        assert replacement.reservation_id != won[winner]
    async with AsyncSession(admin) as db:
        amounts = list(
            await db.scalars(
                select(Reservation.max_amount).filter_by(tenant_id=a.tenant_id, state="reserved")
            )
        )
        assert amounts == [Decimal(70)]


def _check_downgrade(db, tenant_id):
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import update

    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic"))
    revision = scripts.get_revision("c7118_team_receipts")
    assert revision
    with Operations.context(MigrationContext.configure(db)):
        with pytest.raises(RuntimeError, match="credential references must be retained"):
            revision.module.downgrade()
        db.execute(update(Task).values(credential_refs=None))
        with pytest.raises(RuntimeError, match="consumption receipts must be retained"):
            revision.module.downgrade()
        received = select(func.count(Message.model_event_id)).filter_by(tenant_id=tenant_id)
        assert db.scalar(received) == 40


async def test_independent_slot_uses_one_continuation(engines, monkeypatch, tmp_path):
    await pg_slot(engines, monkeypatch, tmp_path)


async def pg_slot(engines, monkeypatch, tmp_path, **options):
    from tests.test_async_tasks import enable_background_work
    from tests.test_team_slot import exercise_slot

    enable_background_work(monkeypatch)
    monkeypatch.setattr(settings, "db_rls_enabled", True)

    admin, app = engines
    sessions = async_sessionmaker(app, expire_on_commit=False)
    for name in (
        "app.async_tasks.service",
        "app.async_tasks.results",
        "app.async_tasks.slots",
        "app.chat_recovery.fence",
        "app.services.agent_execution_runtime",
        "app.services.conversation_run_worker",
    ):
        monkeypatch.setattr(name + ".async_session", sessions)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        await exercise_slot(db, monkeypatch, tmp_path, "peer_paused", sessions=sessions, **options)


@pytest.mark.parametrize("preposted", [True, False])
async def test_retry_settlement_and_refund_across_fresh_sessions(
    engines, monkeypatch, preposted, tmp_path
):
    from datetime import UTC, datetime
    from decimal import Decimal

    from app.hooks.base import ModelCharge
    from app.models.conversation_run import ConversationRun
    from app.models.execution_contract import Allocation, ChargeLink, Reservation
    from app.models.organization import Tenant
    from app.services.execution_contract.budget import Quote
    from app.services.execution_contract.settlement import Evidence, Line, reconcile
    from app.services.spend_flush import write_daily_spend
    from app.services.spend_writer import SpendEntry
    from app.team.delivery import confirm, dispatch, prepare
    from app.tenancy.limit_usage import period_of, spend_used

    sessions, root, children = await _batch_team(engines, monkeypatch)
    ctx = root.fence.tenant
    day = datetime.now(UTC).date()
    event = uuid4()
    from app.services import spend_journal
    from app.services.execution_contract.model_receipts import link_model_receipts

    journals = [tmp_path / path for path in ("original", "replica")]
    call = ModelCharge(event, 10, 20, 52, None, day)
    async with tenant_session(ctx, maker=sessions) as db:
        run = await db.get_one(ConversationRun, root.fence.run_id)
        period = period_of((await db.get_one(Tenant, ctx.tenant_id)).settings)
        report = await send(db, children[0], "cost", "report", "비용 집계", to=root.task_id)
        await db.commit()
        receipt = await prepare(db, root, report.id, Quote(Decimal(70), "v1", "fixture"))
        await db.commit()
        item = await dispatch(db, root, report.id)
        await db.commit()
        await confirm(db, root, item, "saved")
        await db.commit()
        entry = SpendEntry(
            day,
            ctx.user_id,
            10,
            20,
            Decimal(52),
            run.agent_id,
            org_id=ctx.org_id,
            tenant_id=ctx.tenant_id,
            event_id=event,
        )
        for path in journals:
            spend_journal.save(path, entry).file.close()
        report.model_output_id = "output"
        report.model_event_id = event
        report.consuming_generation = root.fence.generation
        if preposted:
            await write_daily_spend(db, [entry])
            await link_model_receipts(db, run, (call,))
        unknown = await reconcile(db, item.attempt_id, Evidence("unknown", ""))
        assert unknown.accounting_state == "unknown"
        await db.commit()
        hold = await db.get_one(Reservation, receipt.reservation_id, populate_existing=True)
        assert hold.max_amount == 70 and hold.actual_amount is None
        assert set(await db.scalars(select(Allocation.released))) == {0}

    async def replay(saved):
        assert saved.event_id == event and saved.tenant_id == ctx.tenant_id
        async with tenant_session(ctx, maker=sessions) as db:
            await write_daily_spend(db, [saved])
            await db.commit()

    async def before_commit(saved):
        async with tenant_session(ctx, maker=sessions) as db:
            await write_daily_spend(db, [saved])
            await db.flush()
            raise ConnectionError

    await spend_journal.replay(journals[1], before_commit, 1)
    assert list(journals[1].glob("*.spend"))
    async with tenant_session(ctx, maker=sessions) as db:
        assert await spend_used(db, "tenant", ctx.tenant_id, period) == (52 if preposted else 0)

    async def lost_ack(saved):
        await replay(saved)
        raise ConnectionError

    await spend_journal.replay(journals[0], lost_ack, 1)
    assert list(journals[0].glob("*.spend"))
    async with tenant_session(ctx, maker=sessions) as db:
        await link_model_receipts(db, await db.get_one(ConversationRun, root.fence.run_id), (call,))
        await db.commit()
        assert await spend_used(db, "tenant", ctx.tenant_id, period) == 52
        next_row = await send(db, children[1], "probe", "report", "정산 대기", to=root.task_id)
        await db.commit()
        mid = next_row.id
        with pytest.raises(ContractError, match="budget_exceeded"):
            await prepare(db, root, mid, Quote(Decimal("30.01"), "v1", "fixture"))
        await db.rollback()
    async with tenant_session(ctx, maker=sessions) as db:
        current = await db.get_one(Message, item.message_id)
        current.model_event_id = uuid4()
        await db.flush()
        with pytest.raises(ContractError, match="budget_exceeded"):
            await prepare(db, root, mid, Quote(Decimal(30), "v1", "fixture"))
        await db.rollback()
    async with tenant_session(ctx, maker=sessions) as db:
        await prepare(db, root, mid, Quote(Decimal(30), "v1", "fixture"))
        await db.rollback()
    charge = Line.measured(call)
    for _ in range(2):
        async with tenant_session(ctx, maker=sessions) as db:
            settled = await reconcile(
                db, item.attempt_id, Evidence("charged", "provider"), (charge,)
            )
            assert settled.actual == 52
            await write_daily_spend(db, [entry])
            await db.commit()
            assert await spend_used(db, "tenant", ctx.tenant_id, period) == 52
            assert set(await db.scalars(select(Allocation.released))) == {18}
            assert await db.scalar(select(func.count()).select_from(ChargeLink)) == 1
    async with tenant_session(ctx, maker=sessions) as db:
        original = (await db.scalars(select(ChargeLink))).one()
    async with tenant_session(ctx, maker=sessions) as db:
        with pytest.raises(ContractError, match="budget_exceeded"):
            await prepare(db, root, mid, Quote(Decimal("48.01"), "v1", "fixture"))
        await db.rollback()
        await prepare(db, root, mid, Quote(Decimal("48"), "v1", "fixture"))
        await db.rollback()
    for path in reversed(journals):
        await spend_journal.replay(path, replay, 1)
        assert not list(path.iterdir())
    refund = Line(uuid4(), Decimal(2), day, correction_of=original.charge_id)
    correction = Evidence("charged", "adjustment", uuid4(), "refund")
    for _ in range(2):
        async with tenant_session(ctx, maker=sessions) as db:
            assert (await reconcile(db, item.attempt_id, correction, (refund,))).actual == 50
            await db.commit()
            assert await spend_used(db, "tenant", ctx.tenant_id, period) == 50
            assert set(await db.scalars(select(Allocation.released))) == {20}
            assert await db.scalar(select(func.count()).select_from(ChargeLink)) == 2
    async with tenant_session(ctx, maker=sessions) as db:
        from datetime import timedelta

        from app.models.execution_contract import Effect
        from app.services.execution_contract.budget import _lock, _used, _windows
        from app.services.execution_contract.periods import open_periods
        from app.tenancy.company_charges import accounting

        effect = await db.get_one(Effect, receipt.effect_id)
        now = datetime.now(UTC)
        for when, amount in ((now, 50), (now + timedelta(days=45), 0)):
            windows = await _windows(db, effect, Quote(Decimal(1), "v2", "fixture"), when)
            assert {window.kind for window in windows} == {"week", "month"}
            async with accounting(db):
                await open_periods(db, effect.tenant_id, effect.org_id, windows)
                for window in windows:
                    current = await _lock(db, effect, window)
                    assert await _used(db, effect, window, current, uuid4()) == amount
        await db.rollback()
        assert (await db.get_one(Message, mid)).state == "next"
        with pytest.raises(ContractError, match="budget_exceeded"):
            await prepare(db, root, mid, Quote(Decimal("50.01"), "v1", "fixture"))
        await db.rollback()
    async with tenant_session(ctx, maker=sessions) as db:
        last = await prepare(db, root, mid, Quote(Decimal(50), "v1", "fixture"))
        assert last.reservation_id != receipt.reservation_id
        await db.commit()


async def test_decision_during_model_permission_check_with_rls(engines, monkeypatch):
    from tests.test_team_history import decision_during_authorization

    sessions, root, children = await _batch_team(engines, monkeypatch)

    def readers():
        return tenant_session(root.fence.tenant, maker=sessions)

    async with readers() as db:
        await decision_during_authorization(db, root, children[0], readers, monkeypatch, None)
