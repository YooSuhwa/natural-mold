"""Role change history across i68→i69, tenant audit HTTP and PostgreSQL RLS."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.models.audit_event import AuditEvent
from app.models.organization import TenantMember
from tests.authz.company_administration_migration_fixture import (
    INSERT_INVITATION,
    invitation_values,
    seed_company,
)
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.tenant_members_native_fixture import (
    NativeMemberRace,
    NativeSessions,
    login,
    native_clients,
    seed_admin_race,
)

_GRANT = "tenant.role_grant"
_REVOKE = "tenant.role_revoke"


async def _set_roles(
    client: AsyncClient, case: NativeMemberRace, csrf: str, roles: list[str]
) -> None:
    path = f"/api/tenants/{case.tenant_id}"
    overview = await client.get(f"{path}/roles")
    assert overview.status_code == 200
    result = await client.put(
        f"{path}/roles/{case.actors[1].id}",
        json={"roles": roles},
        headers={"X-CSRF-Token": csrf, "If-Match": overview.headers["etag"]},
    )
    assert result.status_code == 200, result.text


async def _visible(client: AsyncClient, case: NativeMemberRace) -> set[str]:
    result = await client.get(
        f"/api/tenants/{case.tenant_id}/audit-events?view=summary&target_type=tenant_role"
    )
    assert result.status_code == 200, result.text
    return {event["id"] for event in result.json()["items"]}


def _assert_rls(lab: RlsLab, scopes: dict[UUID, set[UUID]], ids: set[UUID]) -> None:
    app = sa.create_engine(lab.app_url)
    try:
        for tenant_id, expected in scopes.items():
            with app.begin() as db:
                assert db.scalar(
                    sa.text(
                        "SELECT NOT rolsuper AND NOT rolbypassrls "
                        "FROM pg_roles WHERE rolname=current_user"
                    )
                )
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                    {"tenant": str(tenant_id)},
                )
                rows = set(db.scalars(sa.select(AuditEvent.id).where(AuditEvent.id.in_(ids))))
                assert rows == expected
    finally:
        app.dispose()


@pytest.mark.asyncio
async def test_scoped_role_history_survives_upgrade_and_role_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab() as lab:
        config = alembic_config(lab.admin_url)
        engine = create_async_engine(async_url(lab.admin_url))
        maker = async_sessionmaker(engine, expire_on_commit=False)
        sessions = NativeSessions(maker, maker, maker)
        try:
            company = await seed_admin_race(sessions)
            other = await seed_admin_race(sessions)
            # Seed with the current ORM before exercising the historical audit schema.
            await asyncio.to_thread(command.downgrade, config, "i68_conversation_gate")
            # Both actors in the other company's PUT also belonged to a third company.
            async with maker.begin() as db:
                db.add_all(
                    TenantMember(tenant_id=lab.tenant_b, user_id=user.id) for user in other.actors
                )
            async with native_clients(sessions) as (admin, auditor):
                csrf = await login(admin, company.actors[0])
                await _set_roles(admin, company, csrf, ["auditor"])
                await login(auditor, company.actors[1])
                async with native_clients(sessions) as (foreign, _):
                    foreign_csrf = await login(foreign, other.actors[0])
                    await _set_roles(foreign, other, foreign_csrf, ["auditor"])

                async with maker.begin() as db:
                    original = (
                        await db.scalars(
                            sa.select(AuditEvent).where(AuditEvent.target_type == "tenant_role")
                        )
                    ).all()
                    assert len(original) == 4
                    # Recreate the i68 writer's missing assignment on the actual audit rows.
                    # Membership, tuple outbox, actor, target, action and timestamps stay intact.
                    for row in original:
                        row.tenant_id = row.org_id = None
                    managed = [r for r in original if r.actor_user_id == company.actors[0].id]
                    assert {r.action for r in managed} == {_GRANT, _REVOKE}
                    expected = {r.id for r in managed}
                    basic = {
                        "actor_type": "user",
                        "actor_user_id": company.actors[0].id,
                        "owner_user_id": company.actors[0].id,
                        "target_type": "tenant_role",
                        "target_id": str(company.actors[1].id),
                        "outcome": "success",
                        "action": _GRANT,
                    }
                    legacy_metadata = {"tenant_id": str(company.tenant_id), "roles": ["auditor"]}
                    # A claimed company, an unfamiliar payload, and a stale tuple each lack proof.
                    for metadata, when in (
                        (
                            {**legacy_metadata, "tenant_id": str(other.tenant_id)},
                            managed[0].created_at,
                        ),
                        ({**legacy_metadata, "extra": "unsupported"}, managed[0].created_at),
                        (legacy_metadata, managed[0].created_at + timedelta(days=1)),
                    ):
                        db.add(AuditEvent(**basic, event_metadata=metadata, created_at=when))
                    scoped = AuditEvent(
                        **basic,
                        event_metadata=legacy_metadata,
                        tenant_id=other.tenant_id,
                        org_id=other.organization_ids[0],
                    )
                    db.add(scoped)
                    await db.flush()
                    all_ids = set(
                        await db.scalars(
                            sa.select(AuditEvent.id).where(AuditEvent.target_type == "tenant_role")
                        )
                    )
                assert await _visible(auditor, company) == set()
                await asyncio.to_thread(command.upgrade, config, "i69_tenant_role_audit_scope")
                visible = {str(i) for i in expected}
                assert await _visible(admin, company) == await _visible(auditor, company) == visible
                _assert_rls(
                    lab, {company.tenant_id: expected, other.tenant_id: {scoped.id}}, all_ids
                )
                async with native_clients(sessions) as (foreign, _):
                    await login(foreign, other.actors[0])
                    assert await _visible(foreign, other) == {str(scoped.id)}
                    org = await foreign.get(
                        f"/api/orgs/{other.organization_ids[0]}/audit-events?target_type=tenant_role"
                    )
                    assert org.status_code == 200 and org.json()["items"] == []
                    assert (
                        await foreign.get(
                            f"/api/tenants/{company.tenant_id}/audit-events?view=summary"
                        )
                    ).status_code == 404
                # Revoke the auditor's last company role. Org-admin grants remain intact.
                app_engine = create_async_engine(async_url(lab.app_url))
                app_maker = async_sessionmaker(app_engine, expire_on_commit=False)
                try:
                    monkeypatch.setattr(settings, "db_rls_enabled", True)
                    async with native_clients(NativeSessions(app_maker, app_maker, maker)) as (
                        app_admin,
                        _,
                    ):
                        app_admin.cookies.update(admin.cookies)
                        await _set_roles(app_admin, company, csrf, [])
                        assert len(await _visible(app_admin, company) - visible) == 1
                finally:
                    await app_engine.dispose()
                assert (
                    await auditor.get(f"/api/tenants/{company.tenant_id}/audit-events?view=summary")
                ).status_code == 403
                for change, target in (
                    (command.downgrade, "i68_conversation_gate"),
                    (command.upgrade, "i69_tenant_role_audit_scope"),
                ):
                    await asyncio.to_thread(change, config, target)
                    assert await _visible(admin, company) >= visible
                    _assert_rls(
                        lab, {company.tenant_id: expected, other.tenant_id: {scoped.id}}, all_ids
                    )
        finally:
            await engine.dispose()


def test_legacy_invitation_and_registration_follow_issued_evidence() -> None:
    with rls_lab() as lab:
        config = alembic_config(lab.admin_url)
        command.downgrade(config, "i68_conversation_gate")
        with lab.admin.begin() as db:
            seed = seed_company(db)
            db.execute(
                sa.insert(TenantMember).values(tenant_id=seed.tenant_id, user_id=seed.user_id)
            )
            invite = invitation_values(seed)
            accepted = datetime.now(UTC)
            invite.update(status="accepted", accepted_by=seed.user_id, accepted_at=accepted)
            db.execute(INSERT_INVITATION, dict(invite))
            base = {
                "actor_type": "user",
                "actor_user_id": seed.user_id,
                "owner_user_id": seed.user_id,
                "outcome": "success",
                "created_at": accepted.replace(tzinfo=None),
            }
            db.execute(
                sa.insert(AuditEvent).values(
                    **base,
                    action="tenant.invitation_accept",
                    target_type="tenant_invitation",
                    target_id=str(invite["id"]),
                    event_metadata={"source": "invitation", "tenant_id": str(seed.tenant_id)},
                )
            )
            signup = {
                "tenant_id": str(seed.tenant_id),
                "org_id": str(seed.org_id),
                "source": "registration",
                "role": "admin",
                "principal_id": str(seed.user_id),
                "bootstrap": True,
                "personal": False,
                "authz_epoch": 1,
            }
            inv_meta = {"tenant_id": str(seed.tenant_id), "source": "invitation"}
            expected, all_ids = set(), set()
            for target, subject, metadata, known in (
                ("tenant", seed.tenant_id, signup, True),
                ("tenant", lab.tenant_b, signup, False),
                ("tenant", seed.tenant_id, {**signup, "bootstrap": False}, False),
                ("tenant", seed.tenant_id, {**signup, "bootstrap": "true"}, False),
                ("tenant", seed.tenant_id, {**signup, "authz_epoch": 1.5}, False),
                ("tenant_role_grant", seed.user_id, inv_meta, True),
                (
                    "tenant_role_grant",
                    seed.user_id,
                    {**inv_meta, "tenant_id": str(lab.tenant_b)},
                    False,
                ),
            ):
                event_id = uuid4()
                db.execute(
                    sa.insert(AuditEvent).values(
                        **base,
                        action=_GRANT,
                        id=event_id,
                        target_type=target,
                        target_id=str(subject),
                        event_metadata=metadata,
                    )
                )
                all_ids.add(event_id)
                if known:
                    expected.add(event_id)
        command.upgrade(config, "i69_tenant_role_audit_scope")
        _assert_rls(lab, {seed.tenant_id: expected, lab.tenant_b: set()}, all_ids)
