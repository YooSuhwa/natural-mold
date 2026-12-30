import asyncio
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.authz.client import open_client
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.tuple_types import RelationTuple
from app.config import settings
from app.database import platform_session
from app.dependencies import get_db
from app.migrations.org_authz_v1.rls_activation import set_rls
from app.models import Agent, Model, Organization, OrganizationMember, TenantMember, User
from app.models.audit_event import AuditEvent
from app.models.marketplace import MarketplaceItem
from app.models.organization import TenantRoleGrant
from app.services.model_service import fill_catalog_facts
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.openfga_fixture import openfga_url as openfga_url
from tests.authz.platform_tenant_suspension_native_fixture import _client
from tests.integration.test_room_membership_projection_recovery import live_config as live_config
from tests.test_model_input_limits import catalog as catalog
from tests.test_model_input_limits import libraries as libraries

pytestmark = pytest.mark.integration


def provide(service):
    return lambda: service


def seed(lab):
    user, model, other = uuid4(), uuid4(), uuid4()
    orgs = []
    items = []
    with lab.admin.begin() as db:
        db.execute(
            sa.insert(User).values(
                id=user, name="Tester", email=f"{user}@example.com", is_super_user=True
            )
        )
        for key in (model, other):
            db.execute(
                sa.insert(Model).values(
                    id=key, provider="test", model_name=key.hex, display_name="Fixture"
                )
            )
        for company in (lab.tenant_a, lab.tenant_b):
            db.execute(sa.insert(TenantMember).values(tenant_id=company, user_id=user))
        for tenant, count in [(lab.tenant_a, 3), (lab.tenant_a, 2), (lab.tenant_b, 4)]:
            org, item = uuid4(), uuid4()
            orgs.append(org)
            items.append(item)
            db.execute(
                sa.insert(Organization).values(id=org, tenant_id=tenant, name="Org", slug=org.hex)
            )
            scope = {"tenant_id": tenant, "org_id": org, "user_id": user}
            db.execute(sa.insert(OrganizationMember).values(**scope))
            for key in [model] * count + ([other] if tenant == lab.tenant_b else []):
                name = uuid4().hex
                db.execute(
                    sa.insert(Agent).values(
                        **scope,
                        id=uuid4(),
                        name=name,
                        runtime_name=name,
                        system_prompt="test",
                        model_id=key,
                    )
                )
            db.execute(
                sa.insert(MarketplaceItem).values(
                    id=item,
                    tenant_id=tenant,
                    org_id=org,
                    owner_user_id=user,
                    slug=item.hex,
                    name="Report",
                    resource_type="skill",
                    status="published",
                    visibility="public",
                    is_listed=False,
                    is_system=False,
                )
            )
    return user, model, other, orgs, items


async def assert_waits_for_eligibility(lab, http, item, change):
    with lab.admin.begin() as writer:
        writer.execute(
            sa.update(MarketplaceItem).where(MarketplaceItem.id == item).values(**change)
        )
        waiting = asyncio.create_task(
            http.post(f"/api/marketplace/admin/items/{item}/listed", json={"is_listed": True})
        )
        try:
            async with asyncio.timeout(30):
                while not writer.scalar(
                    sa.text(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks "
                        "WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
                    )
                ):
                    assert not waiting.done(), (
                        "approval returned before the other transaction committed"
                    )
                    await asyncio.sleep(0.02)
        except BaseException:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
            raise
    response = await asyncio.wait_for(waiting, 30)
    assert response.status_code == 404
    with lab.admin.begin() as read:
        assert (
            read.scalar(sa.select(MarketplaceItem.is_listed).where(MarketplaceItem.id == item))
            is False
        )
        assert not read.scalar(
            sa.select(AuditEvent.id).where(
                AuditEvent.target_id == str(item),
                AuditEvent.action.in_(
                    ["marketplace.admin_set_listed", "marketplace.super_moderation"]
                ),
            )
        )
        read.execute(
            sa.update(MarketplaceItem)
            .where(MarketplaceItem.id == item)
            .values(status="published", visibility="public")
        )


@pytest.mark.parametrize("rls", [True, False])
async def test_catalog_matrix(raw_test_app, live_config, monkeypatch, rls):
    monkeypatch.setattr(settings, "db_rls_enabled", rls)
    with rls_lab() as lab:
        if not rls:
            with lab.admin.begin() as db:
                set_rls(db, enabled=False)
        user, model, peer, orgs, items = seed(lab)
        engine = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr("app.database.async_session", sessions)
        monkeypatch.delitem(raw_test_app.dependency_overrides, get_db)
        live_config.authz_enforce_types = "llm_model,marketplace_item"
        try:
            async with (
                open_client(live_config) as fga,
                _client(sessions, raw_test_app, user, super_user=True) as http,
            ):
                await fga.write(
                    [
                        RelationTuple(f"user:{user}", "consumer", f"llm_model:{key}")
                        for key in (model, peer)
                    ]
                )
                for mode in ("legacy", "shadow", "enforce"):
                    live_config.authz_mode = mode
                    authz = AuthzService.from_settings(fga, live_config)
                    monkeypatch.setitem(
                        raw_test_app.dependency_overrides, get_authz, provide(authz)
                    )
                    for org, expected in zip(orgs, [5, 5, 4], strict=True):
                        http.cookies.set(ACTIVE_ORG_COOKIE, str(org))
                        for hidden in [True, False]:
                            response = await http.get(
                                "/api/models", params={"include_hidden": hidden}
                            )
                            assert response.status_code == 200
                            rows = {row["id"]: row for row in response.json()}
                            assert rows[str(model)]["agent_count"] == expected
                            assert rows[str(model)]["agent_count_scope"] == "company"
                            assert rows[str(peer)]["agent_count"] == int(org == orgs[-1])
                    http.cookies.set(ACTIVE_ORG_COOKIE, str(orgs[0]))
                    path = f"/api/models/{peer}"
                    assert (await http.delete(path)).status_code == 409
                    assert (
                        await http.patch(
                            path, json={"kind": "embedding", "embedding_dimensions": 1536}
                        )
                    ).status_code == 409
                    for item, status in zip(items, [200, 404, 404], strict=True):
                        response = await http.post(
                            f"/api/marketplace/admin/items/{item}/listed", json={"is_listed": True}
                        )
                        assert response.status_code == status
                http.cookies.set(ACTIVE_ORG_COOKIE, str(orgs[-1]))
                for change in [{"status": "disabled"}, {"visibility": "private"}]:
                    await assert_waits_for_eligibility(lab, http, items[-1], change)
        finally:
            await engine.dispose()


async def test_concurrent_model_and_policy_edits_require_current_versions(
    raw_test_app, monkeypatch
):
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    with rls_lab() as lab:
        user, model, peer, orgs, _ = seed(lab)
        with lab.admin.begin() as connection:
            connection.execute(
                sa.insert(TenantRoleGrant).values(
                    tenant_id=lab.tenant_a, user_id=user, role="admin"
                )
            )
        engine = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr("app.database.async_session", sessions)
        monkeypatch.delitem(raw_test_app.dependency_overrides, get_db)
        try:
            async with _client(sessions, raw_test_app, user, super_user=True) as http:
                http.cookies.set(ACTIVE_ORG_COOKIE, str(orgs[0]))
                path = f"/api/models/{model}"
                detail = await http.get(path)
                assert detail.status_code == 200, detail.text
                version = detail.headers["etag"]
                writes = await asyncio.gather(
                    *(
                        http.patch(
                            path,
                            headers={"If-Match": version},
                            json={"cost_per_cache_read_token": price},
                        )
                        for price in (0.000002, 0.000004)
                    )
                )
                assert sorted(response.status_code for response in writes) == [200, 409], [
                    response.text for response in writes
                ]
                winner = next(response for response in writes if response.status_code == 200)
                final = await http.get(path)
                assert final.headers["etag"] == winner.headers["etag"] != version
                assert (
                    final.json()["cost_per_cache_read_token"]
                    == winner.json()["cost_per_cache_read_token"]
                )

                policy = f"/api/tenants/{lab.tenant_a}/model-routing"
                current = await http.get(policy)
                assert current.status_code == 200, current.text
                assert current.json()["mode"] == "off"
                choices = await asyncio.gather(
                    *(
                        http.put(
                            policy,
                            headers={"If-Match": current.headers["etag"]},
                            json={
                                "mode": "observe",
                                "light_model_id": str(candidate),
                                "org_ids": [str(orgs[0])],
                            },
                        )
                        for candidate in (model, peer)
                    )
                )
                assert sorted(response.status_code for response in choices) == [200, 409], [
                    response.text for response in choices
                ]
                saved = next(response for response in choices if response.status_code == 200)
                persisted = await http.get(policy)
                assert persisted.headers["etag"] == saved.headers["etag"] != current.headers["etag"]
                assert persisted.json()["light_model_id"] == saved.json()["light_model_id"]
                summary = await http.get(f"{policy}/summary")
                assert summary.status_code == 200, summary.text
                assert summary.json()["runs"] == 0
        finally:
            await engine.dispose()


@pytest.mark.usefixtures("libraries", "catalog")
async def test_two_servers_fill_limits_in_one_order_and_keep_what_was_typed(monkeypatch):
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    typed, empty = sorted((uuid4(), uuid4()))
    models = sa.select(Model.id, Model.context_window).where(Model.id.in_((typed, empty)))
    with rls_lab() as lab:
        with lab.admin.begin() as db:
            for key, name in ((empty, "plain"), (typed, "shared")):
                db.execute(
                    sa.insert(Model).values(
                        id=key, provider="openai", model_name=name, display_name="Fixture"
                    )
                )
        engine = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def fill() -> int:
            async with platform_session("scheduler.model_catalog", maker=sessions) as db:
                filled = await fill_catalog_facts(db)
                await db.commit()
                return filled

        def waiting() -> int:
            """Read in a transaction of its own: PostgreSQL keeps the first answer until it ends."""
            with lab.admin.begin() as watcher:
                return watcher.scalar(
                    sa.text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                    )
                )

        fills = []
        try:
            with lab.admin.begin() as writer:
                writer.execute(
                    sa.update(Model).where(Model.id == typed).values(context_window=50_000)
                )
                fills = [asyncio.create_task(fill()) for _ in range(2)]
                async with asyncio.timeout(30):
                    while waiting() < 2:
                        assert not any(task.done() for task in fills)
                        await asyncio.sleep(0.02)
                with lab.admin.begin() as other:
                    free = models.where(Model.id == empty).with_for_update(skip_locked=True)
                    assert other.execute(free).all() == [(empty, None)], (
                        "a server took a later model first; two servers can then block each other"
                    )
            async with asyncio.timeout(30):
                assert sorted(await asyncio.gather(*fills)) == [0, 1]
            with lab.admin.begin() as db:
                assert dict(db.execute(models).tuples().all()) == {typed: 50_000, empty: 128_000}
        finally:
            for task in fills:
                task.cancel()
            await asyncio.gather(*fills, return_exceptions=True)
            await engine.dispose()
