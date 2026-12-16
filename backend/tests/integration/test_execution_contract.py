"""Use only a disposable, migrated PostgreSQL 16 database with a separate DML role."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.execution_contract import ExecutionRequest
from app.models.organization import Organization, Tenant
from app.services.execution_contract.identity import Scope

pytestmark = pytest.mark.skipif(
    not os.getenv("S0_TEST_APP_URL"), reason="isolated PostgreSQL role required"
)


@pytest.fixture
async def engines():
    admin = make_url(os.environ["DATABASE_URL"])
    role = make_url(os.environ["S0_TEST_APP_URL"])
    for url in (role, make_url(os.environ["DATABASE_URL_SYNC"])):
        assert (url.host, url.port, url.database) == (admin.host, admin.port, admin.database)
    assert (
        admin.host in ("localhost", "127.0.0.1")
        and admin.database
        and admin.database.startswith("s0")
    )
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
            assert error.value.orig.sqlstate == "42501"
            await db.rollback()
        assert not (await db.scalars(select(ExecutionRequest))).all()


async def test_g07_two_organizations_first_period(engines):
    import asyncio
    from decimal import Decimal

    from app.models.execution_contract import Effect, Reservation
    from app.services.execution_contract.budget import Quote, reserve
    from app.services.execution_contract.identity import ContractError

    owner, app = engines
    t, a, b, user = [uuid4() for _ in range(4)]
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
