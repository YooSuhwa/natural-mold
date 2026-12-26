"""Use only a disposable, migrated PostgreSQL 16 database with a separate DML role."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.execution_contract import ExecutionRequest
from app.models.organization import Organization, Tenant
from app.services.execution_contract.identity import Scope


@pytest.fixture(scope="module")
def isolated_urls():
    if not os.getenv("S0_TEST_APP_URL"):
        from tests.authz.i06_rls_lab import async_url, rls_lab

        with rls_lab() as lab:
            yield make_url(async_url(lab.admin_url)), make_url(async_url(lab.app_url))
        return
    admin = make_url(os.environ["DATABASE_URL"])
    role = make_url(os.environ["S0_TEST_APP_URL"])
    for url in (role, make_url(os.environ["DATABASE_URL_SYNC"])):
        assert (url.host, url.port, url.database) == (admin.host, admin.port, admin.database)
    assert (
        admin.host in ("localhost", "127.0.0.1")
        and admin.database
        and admin.database.startswith("s0")
    )
    yield admin, role


@pytest.fixture
async def engines(isolated_urls):
    admin, role = isolated_urls
    owner, app = create_async_engine(admin), create_async_engine(role)
    try:
        async with app.connect() as conn:
            assert await conn.scalar(
                text(
                    "SELECT NOT rolsuper AND NOT rolbypassrls "
                    "FROM pg_roles WHERE rolname=current_user"
                )
            )
            assert (
                await conn.scalar(text("SELECT current_setting('server_version_num')::int / 10000"))
                == 16
            )
        yield owner, app
    finally:
        await app.dispose()
        await owner.dispose()


async def seed_company(db, tenant, *orgs):
    db.add(
        Tenant(
            id=tenant,
            name="test",
            slug=tenant.hex,
            secrets_namespace=tenant.hex,
            limits={"monthly_spend_limit": "100"},
        )
    )
    await db.flush()
    for org in orgs:
        db.add(Organization(id=org, tenant_id=tenant, name="test", slug=org.hex))
    await db.flush()


async def set_scope(db, scope):
    await db.execute(
        text("SELECT set_config('app.tenant_id',:tenant,true), set_config('app.org_id',:org,true)"),
        {"tenant": str(scope.tenant_id), "org": str(scope.org_id or "")},
    )


def sample(scope, user):
    return ExecutionRequest(
        **scope.columns(),
        source_kind="inspection",
        source_id="job",
        caller_user_id=user,
        target_id=user,
        revision=1,
        accept_key="a" * 64,
        input_digest="b" * 64,
        digest_key_version="v1",
        config_digest="c" * 64,
        deadline=datetime.now(UTC) + timedelta(hours=1),
        timezone="UTC",
    )


async def test_g03_forced_scope_and_null_organization(engines):
    owner, app = engines
    t, u, a, b, c, user = [uuid4() for _ in range(6)]
    scopes = [Scope(t, a), Scope(t, b), Scope(u, c), Scope(t, None)]
    async with AsyncSession(owner) as db:
        await seed_company(db, t, a, b)
        await seed_company(db, u, c)
        await db.commit()
    async with AsyncSession(app) as db:
        for scope in scopes:
            await set_scope(db, scope)
            if not scope.org_id:
                await db.execute(text("SET LOCAL app.execution_accounting='on'"))
            db.add(sample(scope, user))
            await db.commit()
            await set_scope(db, scope)
            if not scope.org_id:
                await db.execute(text("SET LOCAL app.execution_accounting='on'"))
            db.add(sample(scope, user))
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
        for scope in scopes:
            await set_scope(db, scope)
            rows = (
                await db.scalars(
                    select(ExecutionRequest).where(ExecutionRequest.caller_user_id == user)
                )
            ).all()
            assert [row.org_id for row in rows] == ([scope.org_id] if scope.org_id else [])
            await db.rollback()
        for other in scopes[1:]:
            await set_scope(db, scopes[0])
            obj = sample(other, user)
            obj.accept_key = "d" * 64
            db.add(obj)
            with pytest.raises(DBAPIError) as error:
                await db.flush()
            assert getattr(error.value.orig, "sqlstate", None) == "42501"
            await db.rollback()
        assert not (await db.scalars(select(ExecutionRequest))).all()


async def test_g07_two_organizations_first_period(engines, monkeypatch):
    import asyncio
    from decimal import Decimal

    from app.models.execution_contract import Effect, Reservation
    from app.services.execution_contract.budget import Quote, reserve
    from app.services.execution_contract.identity import ContractError

    owner, app = engines
    t, a, b, user = [uuid4() for _ in range(4)]
    from app.config import settings

    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {t: [a, b]})
    refs = []
    async with AsyncSession(owner) as db:
        await seed_company(db, t, a, b)
        for org in (a, b):
            scope = Scope(t, org)
            request = sample(scope, user)
            db.add(request)
            await db.flush()
            effect = Effect(
                **scope.columns(),
                request_id=request.request_id,
                path_id=uuid4(),
                call_id="call",
                slot_key="turn-1",
                effect_kind="search",
                args_digest="b" * 64,
                plan_digest="c" * 64,
                idempotency_class="none",
            )
            db.add(effect)
            await db.flush()
            refs.append((scope, effect.effect_id))
        await db.commit()
    barrier = asyncio.Barrier(2)

    async def worker(scope, eid):
        async with AsyncSession(app) as db:
            await set_scope(db, scope)
            effect = await db.get(Effect, eid)
            assert effect
            await barrier.wait()
            try:
                hold = await reserve(db, effect, Quote(Decimal(70), "v1", "search", "company"))
            except ContractError as exc:
                assert exc.code == "budget_exceeded"
                await db.commit()
                return False
            assert hold.max_amount == 70
            print("G07", effect.request_id, eid, hold.reservation_id)
            await db.commit()
            return True

    assert sum(await asyncio.gather(*(worker(*ref) for ref in refs))) == 1
    async with AsyncSession(owner) as db:
        held = (
            await db.scalars(select(Reservation.max_amount).where(Reservation.tenant_id == t))
        ).all()
        assert held == [Decimal(70)]
        print("G07 held", held, "available", 100 - sum(held))
        assert 100 - sum(held) == 30
        winner = await db.scalar(select(Reservation.org_id).where(Reservation.tenant_id == t))
    async with AsyncSession(app) as db:
        await set_scope(db, Scope(t, b if winner == a else a))
        await db.execute(text("SET LOCAL app.execution_accounting='on'"))
        assert await db.scalar(select(Reservation.org_id)) == winner
        deleted = await db.scalar(
            text("DELETE FROM execution_reservation_scopes RETURNING reservation_id")
        )
        assert deleted is None


async def seed_chat(db, ctx, *, before_moldy_marker: bool = False):
    from app.agent_runtime.identity import make_agent_runtime_name
    from app.models.agent import Agent
    from app.models.conversation import Conversation
    from app.models.model import Model
    from app.models.organization import OrganizationMember, TenantMember
    from app.models.user import User

    t, o, u = ctx.tenant_id, ctx.org_id, ctx.user_id
    await seed_company(db, t, o)
    db.add(User(id=u, email=f"{u}@example.test", name="caller"))
    model_id = uuid4()
    await db.execute(
        insert(Model).values(
            id=model_id, provider="openai", model_name="fixture", display_name="test"
        )
    )
    db.add(TenantMember(tenant_id=t, user_id=u))
    await db.flush()
    db.add(OrganizationMember(tenant_id=t, org_id=o, user_id=u))
    await db.flush()
    agent_id = uuid4()
    values = {
        "id": agent_id,
        "org_id": o,
        "tenant_id": t,
        "user_id": u,
        "name": "test",
        "system_prompt": "test",
        "model_id": model_id,
    }
    if before_moldy_marker:
        await db.execute(
            insert(Agent).values(**values, runtime_name=make_agent_runtime_name(agent_id))
        )
    else:
        db.add(Agent(**values))
        await db.flush()
    conv = Conversation(
        agent_id=agent_id,
        title="chat",
        user_id=u,
        tenant_id=t,
        org_id=o,
        agent_name_snapshot="test",
        last_activity_at=datetime.now(UTC),
    )
    db.add(conv)
    await db.flush()
    return conv.id, agent_id


async def test_g02_g04_g11_worker_resume_race(engines, monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.authz.execution_access import Pins, check_access
    from app.authz.org_context import OrgContext
    from app.config import settings
    from app.database import tenant_session
    from app.models.conversation_run import ConversationRun
    from app.models.execution_contract import Continuation, Participant
    from app.models.organization import OrganizationMember
    from app.services import conversation_run_queue_service as queue
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.conversation_run_state import transition_run

    owner, app = engines
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with AsyncSession(owner) as db:
        cid, aid = await seed_chat(db, ctx)
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        item = await queue.enqueue_input(
            db,
            conversation_id=cid,
            context=ctx,
            client_request_id="stable",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "test"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        await db.commit()
        bound = await queue.claim_next_input(db, conversation_id=cid, context=ctx)
        assert bound and item.execution_request_id
        rid = bound.run.id
        await db.commit()
    for statement, key in (
        ("UPDATE conversation_runs SET status='stale' WHERE id=:key", rid),
        (
            "UPDATE conversation_run_inputs SET status='canceled',"
            " revision=revision+1 WHERE id=:key",
            item.id,
        ),
    ):
        async with app.begin() as old:
            await old.execute(
                text(
                    "SELECT set_config('app.tenant_id',:t,true),set_config('app.user_id',:u,true)"
                ),
                {"t": str(ctx.tenant_id), "u": str(ctx.user_id)},
            )
            with pytest.raises(DBAPIError, match="execution_worker_required"):
                await old.execute(text(statement), {"key": key})
            await old.rollback()
    async with app.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.tenant_id',:t,true),set_config('app.user_id',:u,true)"),
            {"t": str(ctx.tenant_id), "u": str(ctx.user_id)},
        )
        with pytest.raises(DBAPIError, match="execution_worker_required"):
            await conn.execute(
                text("UPDATE conversation_runs SET status='running' WHERE id=:rid"), {"rid": rid}
            )
        await conn.rollback()
    async with tenant_session(ctx, maker=sessions) as db:
        run = await db.get(ConversationRun, rid, with_for_update=True)
        assert run and run.status == "queued"
        await transition_run(db, run, "running", worker_instance_id="w")
        await transition_run(db, run, "interrupted", interrupt_id="one")
        await db.commit()
    barrier = asyncio.Barrier(2)

    async def resume():
        async with tenant_session(ctx, maker=sessions) as db:
            await barrier.wait()
            try:
                accepted = await admit_chat_execution(
                    db,
                    OwnedExecutionRequest(
                        conversation_id=cid,
                        root_agent_id=aid,
                        context=ctx,
                        source="chat",
                        run_source="resume",
                        parent_run_id=rid,
                        input_preview=None,
                        interrupt_id="one",
                    ),
                )
                await db.commit()
                return accepted.run_id
            except HTTPException as exc:
                assert exc.status_code == 409
                await db.rollback()
                return None

    runs = await asyncio.gather(resume(), resume())
    assert runs.count(None) == 1
    async with tenant_session(ctx, maker=sessions) as db:
        second = await db.scalar(select(Continuation.resumed_run_id))
        assert second in runs and second and second != rid
        actors = (await db.scalars(select(Participant))).all()
        assert len(actors) == 2 and actors[0].path_id == actors[1].path_id
        actor = next(a for a in actors if a.run_id == second)
        assert (await check_access(db, actor.participant_id, "read", Pins(ctx))).allowed
        await db.commit()
        async with AsyncSession(owner) as admin:
            member = await admin.get(OrganizationMember, (ctx.org_id, ctx.user_id))
            assert member
            member.status = "removed"
            await admin.commit()
        assert not (await check_access(db, actor.participant_id, "send", Pins(ctx))).allowed
        print("G02", item.execution_request_id, "first", rid, "resume", runs, "revoked")


@pytest.mark.parametrize("company", [True, False])
async def test_g05_g06_g08_fenced_dispatch_and_ledger(engines, monkeypatch, company):
    from decimal import Decimal

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.authz.execution_access import Pins
    from app.authz.org_context import OrgContext
    from app.chat_recovery import fence, receipts
    from app.config import settings
    from app.database import tenant_session
    from app.hooks.base import ModelCharge
    from app.models.execution_contract import ChargeLink, Participant
    from app.services import conversation_run_queue_service as queue
    from app.services.conversation_run_state import transition_run
    from app.services.execution_contract.budget import Quote, reserve
    from app.services.execution_contract.effects import Intent, claim_effect, plan_effect
    from app.services.execution_contract.identity import ContractError
    from app.services.execution_contract.settlement import Evidence, Line, reconcile
    from app.services.spend_events import stage_in_transaction
    from app.services.spend_flush import write_daily_spend
    from app.services.spend_writer import SpendEntry
    from app.tenancy.limit_usage import period_of, spend_used

    owner, app = engines
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    sessions = async_sessionmaker(app, expire_on_commit=False)
    monkeypatch.setattr(fence, "async_session", sessions)
    async with AsyncSession(owner) as db:
        cid, aid = await seed_chat(db, ctx)
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        item = await queue.enqueue_input(
            db,
            conversation_id=cid,
            context=ctx,
            client_request_id="test",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "test"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        await db.commit()
        bound = await queue.claim_next_input(db, conversation_id=cid, context=ctx)
        assert bound
        await transition_run(db, bound.run, "running", worker_instance_id="first")
        token = fence.claim_run_owner(bound.run, "first")
        await db.commit()
        call = receipts.ToolDispatch("lookup", "test", "f" * 64, True)
        assert await receipts.reserve_dispatch(token, call) is None
        await receipts.confirm_dispatch(token, call, {"ok": True})
        assert await receipts.reserve_dispatch(token, call) == {"ok": True}
        actor = (await db.scalars(select(Participant))).one()
        effect = await plan_effect(
            db, actor, Intent("fee", "fee", "paid", "a" * 64, "b" * 64, "key")
        )
        quote = Quote(Decimal(70), "v1", "stub", "company" if company else "member")
        hold = await reserve(db, effect, quote)
        await db.commit()
        claim = await claim_effect(
            db, effect.effect_id, token, effect.plan_digest, pins=Pins(ctx), paid=True
        )
        assert claim.send and claim.provider_ref
        await db.commit()
        again = await claim_effect(
            db, effect.effect_id, token, effect.plan_digest, pins=Pins(ctx), paid=True
        )
        assert not again.send and again.provider_ref == claim.provider_ref
        await db.commit()
        await reconcile(db, claim.attempt_id, Evidence("unknown", ""))
        await db.commit()
        day, event = datetime.now(UTC).date(), uuid4()
        entry = SpendEntry(
            day,
            ctx.user_id,
            10,
            20,
            Decimal(25),
            aid,
            org_id=ctx.org_id,
            tenant_id=ctx.tenant_id,
            event_id=event,
        )
        if not company:
            await stage_in_transaction(db, [entry])
            await db.commit()
        line = (
            Line(event, Decimal(25), day)
            if company
            else Line.measured(ModelCharge(event, 10, 20, 25, None, day))
        )
        monkeypatch.setattr(settings, "execution_contract_stopped", True)
        for _ in range(2):
            result = await reconcile(db, claim.attempt_id, Evidence("charged", "provider"), (line,))
            assert result.actual == 25
            assert result.accounting_state == ("settled" if company else "confirmed")
            await db.commit()
        with pytest.raises(ContractError, match="unsupported"):
            await reserve(db, effect, quote)
        monkeypatch.setattr(settings, "execution_contract_stopped", False)
        other = await plan_effect(
            db, actor, Intent("other", "other", "paid", "a" * 64, "b" * 64, "key")
        )
        with pytest.raises(ContractError, match="budget_exceeded"):
            await reserve(db, other, Quote(Decimal(76), "v1", "stub", quote.billing))
        assert (await db.scalars(select(ChargeLink.event_id))).all() == [event]
        if not company:
            for _ in range(2):
                await write_daily_spend(db, [entry])
                await db.commit()
        assert (
            await reconcile(db, claim.attempt_id, Evidence("charged", "provider"), (line,))
        ).accounting_state == "settled"
        assert await spend_used(db, "tenant", ctx.tenant_id, period_of({})) == 25
        second = await reserve(db, other, Quote(Decimal(75), "v1", "stub", quote.billing))
        assert second.max_amount == 75
        print(
            "G05/08",
            item.execution_request_id,
            "owner",
            token.generation,
            "fee",
            effect.effect_id,
            "sends",
            int(claim.send) + int(again.send),
            quote.billing,
            hold.max_amount,
            result.actual,
            "available",
            second.max_amount,
            "event",
            event,
        )
        await db.rollback()


async def test_g11_stopped_worker_can_retire_a_settled_input(engines, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.authz.org_context import OrgContext
    from app.config import settings
    from app.database import tenant_session
    from app.models.conversation import Conversation
    from app.services import conversation_run_queue_service as queue
    from app.services.conversation_run_state import transition_run
    from app.services.execution_contract.operations import detach_conversation

    owner, app = engines
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with AsyncSession(owner) as db:
        cid, _ = await seed_chat(db, ctx)
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        item = await queue.enqueue_input(
            db,
            conversation_id=cid,
            context=ctx,
            client_request_id="cleanup",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "test"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        ref = item.execution_request_id
        assert ref
        await db.commit()
        bound = await queue.claim_next_input(db, conversation_id=cid, context=ctx)
        assert bound
        await transition_run(db, bound.run, "running", worker_instance_id="worker")
        await db.commit()
        monkeypatch.setattr(settings, "execution_contract_stopped", True)
        await transition_run(db, bound.run, "canceling")
        await transition_run(db, bound.run, "canceled")
        await db.commit()
        conv = await db.get_one(Conversation, cid, with_for_update=True)
        assert await detach_conversation(db, conv, owner_delete=True)
        await db.commit()
        assert not item.execution_request_id
        req = await db.get_one(ExecutionRequest, ref, populate_existing=True)
        assert req.state == "canceled" and req.root_run_id is None and req.conversation_id is None


async def test_install_plan_and_dependency_scope(engines):
    from app.models.installation_plan import InstallationDependency, InstallationPlan

    owner, app = engines
    tenant, other, a, b, c, user, plan_id = [uuid4() for _ in range(7)]
    async with AsyncSession(owner) as db:
        await seed_company(db, tenant, a, b)
        await seed_company(db, other, c)
        await db.commit()
    async with AsyncSession(app) as db:
        await set_scope(db, Scope(tenant, a))
        db.add(
            InstallationPlan(
                tenant_id=tenant,
                org_id=a,
                plan_id=plan_id,
                actor_id=user,
                client_request_id=uuid4(),
                item_id=uuid4(),
                version_id=uuid4(),
                plan_digest="a" * 64,
                expires_at=datetime.now(UTC) + timedelta(minutes=15),
            )
        )
        await db.flush()
        db.add(
            InstallationDependency(
                plan_id=plan_id,
                path="root",
                logical_key="root",
                tenant_id=tenant,
                org_id=a,
                kind="skill",
                required=True,
                version="a" * 64,
                status="inspection_required",
                operations=["read"],
            )
        )
        await db.commit()
        for scope in (Scope(tenant, b), Scope(other, c), Scope(tenant, None), Scope(tenant, a)):
            await set_scope(db, scope)
            for model in (InstallationPlan, InstallationDependency):
                found = await db.scalar(select(model).filter_by(plan_id=plan_id))
                assert (found is not None) == (scope.org_id == a)
            await db.rollback()
