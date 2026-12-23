"""Goal sandbox writers, cleanup claims, and tenant isolation on PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import database
from app.config import settings
from app.database import SessionTenant, tenant_session
from app.models import Organization, Tenant
from app.models.goal_sandbox import GoalSandbox
from app.services import goal_sandbox_leases as leases
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab

pytestmark = pytest.mark.integration
Maker = async_sessionmaker[database.ShieldedAsyncSession]
TTL = timedelta(minutes=2)


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


@pytest.fixture
async def app_maker(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Maker]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    engine = create_async_engine(async_url(lab.app_url))
    try:
        yield async_sessionmaker(
            engine, class_=database.ShieldedAsyncSession, expire_on_commit=False
        )
    finally:
        await engine.dispose()


def _scope(lab: RlsLab) -> leases.SandboxScope:
    tenant, org = uuid4(), uuid4()
    with lab.admin.begin() as db:
        db.execute(
            sa.insert(Tenant).values(
                id=tenant, name="Tenant", slug=tenant.hex, secrets_namespace=tenant.hex
            )
        )
        db.execute(
            sa.insert(Organization).values(id=org, tenant_id=tenant, name="Org", slug=org.hex)
        )
    return leases.SandboxScope(
        tenant_id=tenant,
        org_id=org,
        user_id=uuid4(),
        conversation_id=uuid4(),
        agent_id=uuid4(),
        goal_id=uuid4(),
        goal_version=1,
        policy_version=1,
        policy_hash="1" * 64,
        image="public-test-image",
        skill_id=uuid4(),
        skill_hash="2" * 64,
    )


async def _compete_for_creation(
    maker: Maker, first_scope: leases.SandboxScope, second_scope: leases.SandboxScope
) -> leases.SandboxClaim:
    ready = asyncio.Barrier(2)

    async def claim_one(scope: leases.SandboxScope) -> leases.SandboxClaim | None:
        tenant = SessionTenant(scope.tenant_id, scope.user_id)
        async with tenant_session(tenant, maker=maker) as db, db.begin():
            await db.execute(sa.text("SELECT 1"))
            await ready.wait()
            return await leases.acquire(db, scope, ttl=TTL)

    async with asyncio.timeout(30):
        results = await asyncio.gather(claim_one(first_scope), claim_one(second_scope))
    winners = [claim for claim in results if claim is not None]
    assert len(winners) == 1
    assert winners[0].action == "create"
    return winners[0]


async def test_two_workers_get_one_creation_claim(lab: RlsLab, app_maker: Maker) -> None:
    scope = _scope(lab)
    await _compete_for_creation(app_maker, scope, scope)


async def test_approved_skills_share_one_writer_until_the_approved_set_changes(
    lab: RlsLab, app_maker: Maker
) -> None:
    base = _scope(lab)
    partner = (uuid4(), "3" * 64)
    members = ((base.skill_id, base.skill_hash), partner)
    first = replace(base, skill_set=members)
    second = replace(base, skill_id=partner[0], skill_hash=partner[1], skill_set=members[::-1])
    claim = await _compete_for_creation(app_maker, first, second)
    tenant = SessionTenant(base.tenant_id, base.user_id)
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        assert await leases.bind_provider(db, claim, "shared-provider")
        assert await leases.record_outputs_ready(db, claim, manifest={})
        assert await leases.finish(db, claim, manifest={})

    other = second if claim.scope.skill_id == first.skill_id else first
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        joined = await leases.acquire(db, other, ttl=TTL)
        assert joined is not None
        assert joined.workspace_id == claim.workspace_id
        assert joined.provider_id == "shared-provider"
        assert joined.action == "connect"

    changed_bytes = replace(first, skill_set=(members[0], (partner[0], "4" * 64)))
    removed_member = replace(first, skill_set=(members[0],))
    workspace_ids = {claim.workspace_id}
    for changed in (changed_bytes, removed_member):
        async with tenant_session(tenant, maker=app_maker) as db, db.begin():
            fresh = await leases.acquire(db, changed, ttl=TTL)
            assert fresh is not None and fresh.action == "create" and fresh.provider_id is None
            assert fresh.workspace_id not in workspace_ids
            workspace_ids.add(fresh.workspace_id)


async def _claim_pause(
    db: database.ShieldedAsyncSession, scope: leases.SandboxScope
) -> leases.SandboxClaim | None:
    now = datetime.now(UTC)
    return await leases.claim_maintenance(
        db, scope.tenant_id, idle_before=now, expire_before=now - timedelta(days=1), ttl=TTL
    )


async def _ready_workspace(app_maker: Maker, scope: leases.SandboxScope) -> leases.SandboxClaim:
    tenant = SessionTenant(scope.tenant_id, scope.user_id)
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        claim = await leases.acquire(db, scope, ttl=TTL)
        assert claim is not None
        assert await leases.bind_provider(db, claim, str(uuid4()))
        assert await leases.record_outputs_ready(db, claim, manifest={})
        assert await leases.finish(db, claim, manifest={})
    return claim


@pytest.mark.parametrize("released_state", ["unresolved", "retiring", "deleting"])
async def test_acquire_ignores_the_released_row_for_the_same_scope(
    lab: RlsLab, app_maker: Maker, released_state: str
) -> None:
    scope = replace(_scope(lab), goal_id=None, goal_version=None)
    released = await _ready_workspace(app_maker, scope)
    tenant = SessionTenant(scope.tenant_id, scope.user_id)
    operation = (
        {
            "operation_token": uuid4(),
            "operation_until": datetime.now(UTC).replace(tzinfo=None) + TTL,
        }
        if released_state == "deleting"
        else {}
    )
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        await db.execute(
            sa.update(GoalSandbox)
            .where(GoalSandbox.id == released.workspace_id)
            .values(state=released_state, **operation)
        )

    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        await db.execute(sa.text("SET LOCAL enable_indexscan = off"))
        await db.execute(sa.text("SET LOCAL enable_bitmapscan = off"))
        claim = await leases.acquire(db, scope, ttl=TTL)
        assert claim is not None
        assert claim.workspace_id != released.workspace_id
        assert claim.action == "create"
        prior = await db.get(GoalSandbox, released.workspace_id)
        assert prior is not None and prior.state == released_state


async def test_new_generations_skip_a_locked_workspace_and_retire_it_later(
    lab: RlsLab, app_maker: Maker
) -> None:
    original = _scope(lab)
    prior = await _ready_workspace(app_maker, original)
    tenant = SessionTenant(original.tenant_id, original.user_id)
    current = replace(original, policy_version=2)
    next_scope = replace(original, policy_version=3)

    async with tenant_session(tenant, maker=app_maker) as owner, owner.begin():
        assert await owner.get(GoalSandbox, prior.workspace_id, with_for_update=True) is not None

        async def acquire_new(scope: leases.SandboxScope) -> None:
            async with tenant_session(tenant, maker=app_maker) as db, db.begin():
                await db.execute(sa.text("SET LOCAL lock_timeout = '30s'"))
                claim = await leases.acquire(db, scope, ttl=TTL)
                assert claim is not None and claim.action == "create"

        await asyncio.gather(acquire_new(current), acquire_new(next_scope))

    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        retry = replace(original, policy_version=4)
        assert await leases.acquire(db, retry, ttl=TTL) is not None
        retired = await db.get(GoalSandbox, prior.workspace_id)
        assert retired is not None
        assert (retired.state, retired.resolution_reason) == ("retiring", "superseded")


async def test_ready_workspace_can_be_claimed_for_execution_or_pause_once(
    lab: RlsLab, app_maker: Maker
) -> None:
    scope = _scope(lab)
    tenant = SessionTenant(scope.tenant_id, scope.user_id)
    initial_claim = await _ready_workspace(app_maker, scope)
    ready = asyncio.Barrier(2)

    async def compete(*, pause: bool) -> leases.SandboxClaim | None:
        async with tenant_session(tenant, maker=app_maker) as db, db.begin():
            await db.execute(sa.text("SELECT 1"))
            await ready.wait()
            if pause:
                return await _claim_pause(db, scope)
            return await leases.acquire(db, scope, ttl=TTL)

    async with asyncio.timeout(30):
        results = await asyncio.gather(compete(pause=False), compete(pause=True))
    winners = [claim for claim in results if claim is not None]
    assert len(winners) == 1
    assert winners[0].workspace_id == initial_claim.workspace_id
    assert winners[0].action in {"connect", "pause"}


async def test_cleanup_cannot_win_while_a_reader_is_active(lab: RlsLab, app_maker: Maker) -> None:
    scope = _scope(lab)
    tenant = SessionTenant(scope.tenant_id, scope.user_id)
    claim = await _ready_workspace(app_maker, scope)
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        token = await leases.acquire_read(db, scope, ttl=TTL)
        assert token is not None

    async def cleanup() -> leases.SandboxClaim | None:
        async with tenant_session(tenant, maker=app_maker) as db, db.begin():
            return await _claim_pause(db, scope)

    assert await cleanup() is None
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        assert await leases.release_read(db, scope, token)
    async with asyncio.timeout(30):
        attempted = await asyncio.gather(cleanup(), cleanup())
    winners = [claim for claim in attempted if claim is not None]
    assert len(winners) == 1
    assert winners[0].action == "pause"
    assert winners[0].workspace_id == claim.workspace_id


async def test_other_company_cannot_see_or_modify_a_known_claim(
    lab: RlsLab, app_maker: Maker
) -> None:
    scope = _scope(lab)
    tenant = SessionTenant(scope.tenant_id, scope.user_id)
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        claim = await leases.acquire(db, scope, ttl=TTL)
        assert claim is not None
    async with tenant_session(SessionTenant(lab.tenant_b), maker=app_maker) as db, db.begin():
        assert not await leases.bind_provider(db, claim, "foreign-id")
        assert (
            await db.scalar(
                sa.text("SELECT id FROM goal_sandboxes WHERE id=:wid"), {"wid": claim.workspace_id}
            )
            is None
        )
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        assert await leases.bind_provider(db, claim, "own-id")


async def test_two_conversations_cannot_take_the_same_standby(
    lab: RlsLab, app_maker: Maker, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from app.services import goal_sandbox_pool as pool

    scope = _scope(lab)
    monkeypatch.setattr(pool, "enabled", lambda: True)
    worker = pool.WarmPool(app_maker)
    wid = uuid4()
    pid = str(uuid4())
    worker.slot = pool.Standby(wid, pid, scope.image, time.monotonic() + 60)
    ready = asyncio.Barrier(2)
    tenant = SessionTenant(scope.tenant_id, scope.user_id)

    async def claim_one(candidate: leases.SandboxScope) -> leases.SandboxClaim:
        async with tenant_session(tenant, maker=app_maker) as db, db.begin():
            await db.execute(sa.text("SELECT 1"))
            await ready.wait()
            claimed = await leases.acquire(db, candidate, ttl=TTL, standby=worker.take)
            assert claimed is not None
            return claimed

    async with asyncio.timeout(30):
        results = await asyncio.gather(
            claim_one(scope), claim_one(replace(scope, conversation_id=uuid4()))
        )
    assert len({r.workspace_id for r in results}) == 2
    assert {r.provider_id for r in results} == {pid, None}
    (winner,) = [r for r in results if r.workspace_id == wid]
    assert winner.provider_id == pid
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        row = await db.get(GoalSandbox, wid)
        assert (
            row and row.provider_id == pid and row.conversation_id == winner.scope.conversation_id
        )
        assert await leases.lock_writer(db, winner)
        assert not await leases.bind_provider(db, winner, "other")
        assert await leases.acquire(db, winner.scope, ttl=TTL, standby=worker.take) is None


async def test_rollback_does_not_recycle_a_standby(
    lab: RlsLab, app_maker: Maker, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from app.services import goal_sandbox_pool as pool

    monkeypatch.setattr(pool, "enabled", lambda: True)
    worker = pool.WarmPool(app_maker)
    scope = _scope(lab)
    tenant = SessionTenant(scope.tenant_id, scope.user_id)
    wid = uuid4()
    worker.slot = pool.Standby(wid, str(uuid4()), scope.image, time.monotonic() + 60)
    async with tenant_session(tenant, maker=app_maker) as db:
        claim = await leases.acquire(db, scope, ttl=TTL, standby=worker.take)
        assert claim and claim.workspace_id == wid
        await db.rollback()
    async with tenant_session(tenant, maker=app_maker) as db, db.begin():
        assert await db.get(GoalSandbox, wid) is None
        replacement = await leases.acquire(db, scope, ttl=TTL, standby=worker.take)
        assert replacement and replacement.workspace_id != wid and replacement.provider_id is None
