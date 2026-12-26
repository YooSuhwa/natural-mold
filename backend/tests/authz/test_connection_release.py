"""Connections nobody can use any more never hold back a member exit or a credential."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies import CurrentUser
from app.models.audit_event import AuditEvent
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.organization import OrganizationMember
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import Tool
from app.services.tenants.member_exit import TenantMemberExitRequest, exit_tenant_member
from tests.authz.d04_support import OTHER_ORG_ID, AuthzSwitch, allow, authz
from tests.authz.e01_support import (
    OTHER_USER_ID,
    TEST_ORG_ID,
    TEST_USER_ID,
    THIRD_USER_ID,
    add_credential,
    add_skill,
    add_tool,
    base,
)
from tests.authz.e02_support import remove, seed_admin
from tests.authz.e09_support import MEMBER, acting_as, make_admin
from tests.authz.tenant_member_exit_fixture import company_exit_fixture
from tests.authz.test_e07_company_credentials import CREDENTIALS, NEW
from tests.authz.test_f04_credential_bindings import _per_user_tool
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession
from tests.connections.versions import connection_headers

__all__ = ["authz"]
OTHER = CurrentUser(id=OTHER_USER_ID, email="other@test.com", name="Other", is_super_user=False)
Rows = set[tuple[UUID, UUID]]


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed_admin(db)


async def connect(
    db: AsyncSession,
    credential: Credential,
    user: UUID,
    tool_id: UUID,
    *,
    org: UUID = TEST_ORG_ID,
    tenant: UUID = TEST_TENANT_ID,
    profile: bool = True,
) -> UUID | None:
    scope = {"tenant_id": tenant, "org_id": org, "user_id": user, "credential_id": credential.id}
    account = None
    if profile:
        account = ConnectionProfile(
            **scope, label=f"계정 {uuid4()}", definition_key=credential.definition_key
        )
        db.add(account)
        await db.flush()
    db.add(
        ResourceCredentialBinding(
            **scope,
            resource_type="tool",
            resource_id=tool_id,
            profile_id=account.id if account else None,
        )
    )
    await db.commit()
    return account.id if account else None


async def left() -> tuple[Rows, Rows]:
    """(user, organization) of the remaining connections and accounts."""
    async with TestSession() as db:
        found = [
            {(user, org) for user, org in await db.execute(select(model.user_id, model.org_id))}
            for model in (ResourceCredentialBinding, ConnectionProfile)
        ]
    return found[0], found[1]


async def removals(user: UUID) -> list[tuple[int, int]]:
    """What each organization's audit record says the exit took away."""
    async with TestSession() as db:
        events = await db.scalars(
            select(AuditEvent).filter_by(action="org.member_remove", target_id=str(user))
        )
        found = [event.event_metadata or {} for event in events]
    return [(item["connections_removed"], item["accounts_removed"]) for item in found]


def uses(credential: Credential, *users: UUID) -> frozenset[tuple[str, str, str]]:
    return frozenset((f"user:{user}", "can_use", f"credential:{credential.id}") for user in users)


def owns(credential: Credential) -> frozenset[tuple[str, str, str]]:
    return allow(*((name, f"credential:{credential.id}") for name in ("can_use", "can_delete")))


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("profile", [True, False])
@pytest.mark.parametrize("action", ["delete", "transfer"])
async def test_a_connected_member_can_leave_one_organization(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    profile: bool,
    enabled: bool,
) -> None:
    monkeypatch.setattr(settings, "connection_profiles_enabled", enabled)
    tool = await _per_user_tool(db)
    account, elsewhere = [await add_credential(db, owner=OTHER_USER_ID) for _ in range(2)]
    elsewhere.org_id = OTHER_ORG_ID
    await connect(db, account, OTHER_USER_ID, tool.id, profile=profile)
    await connect(db, elsewhere, OTHER_USER_ID, uuid4(), org=OTHER_ORG_ID)
    item = {"resource_type": "credential", "resource_id": str(account.id)}
    choice = {"action": action} if action == "delete" else {"new_owner_id": str(THIRD_USER_ID)}
    response = await remove(client, {"reason": "left", "resolutions": [item | choice]})
    assert response.status_code == 200, response.text
    other_org = {(OTHER_USER_ID, OTHER_ORG_ID)}
    assert await left() == (other_org, other_org)
    assert await removals(OTHER_USER_ID) == [(1, int(profile))]


async def test_a_personal_account_on_the_leavers_tool_does_not_hold_the_exit(
    client: AsyncClient, db: AsyncSession
) -> None:
    account = await add_credential(
        db, owner=OTHER_USER_ID, definition_key="google_workspace_oauth2"
    )
    tool = await add_tool(db, owner=OTHER_USER_ID)
    tool.credential_id = account.id
    await db.commit()
    moved = {"resource_type": "tool", "resource_id": str(tool.id)}
    items = [
        {"resource_type": "credential", "resource_id": str(account.id), "action": "delete"},
        {**moved, "new_owner_id": str(THIRD_USER_ID)},
    ]
    response = await remove(client, {"reason": "left", "resolutions": items})
    assert response.status_code == 200, response.text
    assert response.json()["deleted"] == [str(account.id)]


async def test_an_exit_keeps_a_credential_another_member_uses(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch
) -> None:
    shared = await add_credential(db, owner=OTHER_USER_ID)
    await connect(db, shared, THIRD_USER_ID, (await _per_user_tool(db)).id)
    authz.use(uses(shared, THIRD_USER_ID))
    item = {"resource_type": "credential", "resource_id": str(shared.id)}
    blocked = await remove(
        client, {"reason": "left", "resolutions": [{**item, "action": "delete"}]}
    )
    assert blocked.status_code == 409, blocked.text
    error = blocked.json()["error"]
    assert (error["code"], error["details"]) == (
        "credential_in_use",
        {"resources": [], "other_member_count": 1},
    )
    moved = [{**item, "new_owner_id": str(THIRD_USER_ID)}]
    assert (await remove(client, {"reason": "left", "resolutions": moved})).status_code == 200
    kept = {(THIRD_USER_ID, TEST_ORG_ID)}
    assert await left() == (kept, kept)


async def test_a_company_exit_clears_every_organization(db: AsyncSession) -> None:
    fixture = await company_exit_fixture(db)
    tenant = fixture.tenant.id
    for organization in fixture.organizations[:2]:
        shared = await add_credential(db, owner=fixture.actor.id)
        shared.org_id, shared.tenant_id = organization.id, tenant
        for user in (fixture.actor.id, fixture.target.id):
            await connect(db, shared, user, uuid4(), org=organization.id, tenant=tenant)
    await exit_tenant_member(TenantMemberExitRequest(db, tenant, fixture.target.id, fixture.actor))
    await db.commit()
    kept = {(fixture.actor.id, organization.id) for organization in fixture.organizations[:2]}
    assert await left() == (kept, kept)
    recorded = await removals(fixture.target.id)
    assert recorded.count((1, 1)) == 2 and set(recorded) <= {(1, 1), (0, 0)}


@pytest.mark.parametrize("profile", [True, False])
@pytest.mark.parametrize("cause", ["removed", "suspended", "unshared"])
async def test_past_connections_do_not_hold_a_credential(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch, cause: str, profile: bool
) -> None:
    shared = await add_credential(db)
    await connect(db, shared, OTHER_USER_ID, (await _per_user_tool(db)).id, profile=profile)
    if cause == "unshared":
        authz.use(owns(shared))
    else:
        member = await db.get(OrganizationMember, (TEST_ORG_ID, OTHER_USER_ID))
        assert member is not None
        member.status = cause
        await db.commit()
        authz.use(owns(shared) | uses(shared, OTHER_USER_ID))
    response = await client.delete(f"/api/credentials/{shared.id}")
    assert response.status_code == 204, response.text
    assert await left() == (set(), set())


async def test_other_members_are_counted_without_details(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch
) -> None:
    shared = await add_credential(db)
    mine, first, second = [await _per_user_tool(db) for _ in range(3)]
    first.name, second.name = "예산 조회", "인사 기록"
    await connect(db, shared, TEST_USER_ID, mine.id)
    for user, tool in ((OTHER_USER_ID, first), (OTHER_USER_ID, second), (THIRD_USER_ID, first)):
        await connect(db, shared, user, tool.id)
    before = await left()
    authz.use(owns(shared) | uses(shared, OTHER_USER_ID, THIRD_USER_ID))
    blocked = await client.delete(f"/api/credentials/{shared.id}")
    assert blocked.status_code == 409, blocked.text
    details = blocked.json()["error"]["details"]
    assert [use["resource_id"] for use in details["resources"]] == [str(mine.id)]
    assert details["other_member_count"] == 2
    hidden = (OTHER_USER_ID, THIRD_USER_ID, OTHER.email, first.id, second.id, "예산", "인사")
    assert not [value for value in hidden if str(value) in blocked.text]
    assert await left() == before


@pytest.mark.parametrize("kept", [False, True])
async def test_a_new_owner_follows_the_same_rule(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, authz: AuthzSwitch, kept: bool
) -> None:
    key = await add_credential(db)
    await connect(db, key, TEST_USER_ID, (await _per_user_tool(db)).id)
    skill = await add_skill(db, owner=TEST_USER_ID, slug="previous-owner")
    db.add(
        SkillCredentialBinding(
            skill_id=skill.id, user_id=TEST_USER_ID, requirement_key="k", credential_id=key.id
        )
    )
    await db.commit()
    authz.use(owns(key) | allow(("can_govern", f"credential:{key.id}")))
    moved = await client.post(
        f"{base('credential', key.id)}/transfer",
        json={"new_owner_id": str(OTHER_USER_ID), "keep_manager": kept},
    )
    assert moved.status_code == 200, moved.text
    new_owner = (f"user:{OTHER_USER_ID}", "can_delete", f"credential:{key.id}")
    users = (OTHER_USER_ID, TEST_USER_ID) if kept else (OTHER_USER_ID,)
    authz.use(uses(key, *users) | {new_owner})
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        response = await client.delete(f"/api/credentials/{key.id}")
    if kept:
        assert response.status_code == 409, response.text
        assert response.json()["error"]["details"] == {"resources": [], "other_member_count": 1}
        return
    assert response.status_code == 204, response.text
    assert await left() == (set(), set())
    async with TestSession() as other:
        assert await other.scalar(select(SkillCredentialBinding.id)) is None


async def test_a_company_credential_counts_only_members_it_reaches(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await make_admin(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        payload = {**NEW, "allowed_org_ids": [str(TEST_ORG_ID)]}
        created = await client.post(CREDENTIALS, json=payload)
        key = created.json()["id"]
        mine, theirs = await add_tool(db), await add_tool(db, owner=OTHER_USER_ID, name="예산 조회")
        mine.credential_id = theirs.credential_id = UUID(key)
        left_org = {"org_id": OTHER_ORG_ID, "tenant_id": TEST_TENANT_ID, "user_id": TEST_USER_ID}
        db.add(OrganizationMember(**left_org, status="removed"))
        shared = await db.get_one(Credential, UUID(key))
        await connect(db, shared, TEST_USER_ID, uuid4(), org=OTHER_ORG_ID)
        path = f"{CREDENTIALS}/{key}"
        blocked = await client.delete(path)
        assert blocked.status_code == 409, blocked.text
        details = blocked.json()["error"]["details"]
        assert [use["resource_id"] for use in details["resources"]] == [str(mine.id)]
        assert details["other_member_count"] == 1
        assert theirs.name not in blocked.text and str(theirs.id) not in blocked.text
        await db.delete(await db.get_one(Tool, mine.id))
        await db.commit()
        version = {"If-Match": created.headers["ETag"]}
        changed = await client.patch(path, json={"allowed_org_ids": []}, headers=version)
        assert changed.status_code == 200, changed.text
        assert (await client.delete(path)).status_code == 204
    assert await left() == (set(), set())


async def test_turning_accounts_off_deletes_connections_with_the_credential(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = await add_credential(db)
    tool = await _per_user_tool(db)
    for user in (TEST_USER_ID, OTHER_USER_ID):
        await connect(db, shared, user, tool.id)
    authz.use(owns(shared) | uses(shared, OTHER_USER_ID))
    monkeypatch.setattr(settings, "connection_profiles_enabled", False)
    response = await client.delete(f"/api/credentials/{shared.id}")
    assert response.status_code == 204, response.text
    assert await left() == (set(), set())


@pytest.mark.parametrize("usable", [False, True])
async def test_disconnecting_an_account_waits_only_for_members_who_use_it(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch, usable: bool
) -> None:
    shared = await add_credential(db)
    tool = await _per_user_tool(db)
    account = ConnectionProfile(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=TEST_USER_ID,
        credential_id=shared.id,
        label="내 계정",
        definition_key=shared.definition_key,
    )
    db.add(account)
    await connect(db, shared, OTHER_USER_ID, tool.id)
    authz.use(owns(shared) | (uses(shared, OTHER_USER_ID) if usable else frozenset()))
    response = await client.delete(
        f"/api/connections/{account.id}", headers=await connection_headers(client)
    )
    assert response.status_code == (409 if usable else 200), response.text
    if usable:
        assert response.json()["error"]["details"] == {"resources": [], "other_member_count": 1}
    assert (OTHER_USER_ID, TEST_ORG_ID) in (await left())[0]
