from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_pins import ResourcePin, bindings_current
from app.authz.org_context import OrgContext
from app.models.connection_profile import ConnectionProfile
from app.models.resource_credential_binding import ResourceCredentialBinding
from tests.authz.e01_support import OTHER_USER_ID, TEST_ORG_ID, add_credential, add_tool, seed
from tests.authz.test_f04_credential_bindings import URL, _per_user_tool
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.connections.versions import connection_headers


@pytest.fixture(autouse=True)
async def scope(db: AsyncSession) -> None:
    await seed(db)


async def _profile(db: AsyncSession, *, owner=TEST_USER_ID, status="active"):
    credential = await add_credential(db, owner=owner)
    profile = ConnectionProfile(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=owner,
        label=f"계정 {uuid4()}",
        credential_id=credential.id,
        definition_key=credential.definition_key,
        status=status,
    )
    db.add(profile)
    await db.commit()
    return profile


async def test_selected_account_and_default_survive_a_switch(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await _per_user_tool(db)
    first, second = await _profile(db), await _profile(db)
    url = f"{URL}/tool/{tool.id}"
    for profile, default in ((first, True), (second, False), (second, True)):
        response = await client.put(
            url,
            json={"profile_id": str(profile.id), "is_default": default},
            headers=await connection_headers(client),
        )
        assert response.status_code == 200, response.text
        assert response.json()["profile_id"] == str(profile.id)
        assert response.json()["is_default"] is default
    current = (await client.get(URL)).json()
    assert {c["profile_id"]: c["is_default"] for c in current} == {
        str(first.id): False,
        str(second.id): True,
    }
    ctx = OrgContext(TEST_ORG_ID, TEST_TENANT_ID, TEST_USER_ID)
    assert first.credential_id is not None
    pin = ResourcePin(first.credential_id, "", "tool", tool.id, "per_user", profile_id=first.id)
    assert await bindings_current(db, ctx, TEST_USER_ID, [pin])
    unpinned = ResourcePin(first.credential_id, "", "tool", tool.id, "per_user")
    assert not await bindings_current(db, ctx, TEST_USER_ID, [unpinned])
    assert (
        await client.delete(
            url, params={"profile_id": str(first.id)}, headers=await connection_headers(client)
        )
    ).status_code == 204
    assert not await bindings_current(db, ctx, TEST_USER_ID, [pin])
    assert (await client.get(URL)).json()[0]["profile_id"] == str(second.id)


async def test_no_default_never_selects_a_random_account(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await _per_user_tool(db)
    profile = await _profile(db)
    url = f"{URL}/tool/{tool.id}"
    response = await client.put(
        url,
        json={"profile_id": str(profile.id), "is_default": False},
        headers=await connection_headers(client),
    )
    assert response.status_code == 200, response.text
    assert (await client.delete(url)).status_code == 404
    ctx = OrgContext(TEST_ORG_ID, TEST_TENANT_ID, TEST_USER_ID)
    assert profile.credential_id is not None
    pin = ResourcePin(profile.credential_id, "", "tool", tool.id, "per_user")
    assert not await bindings_current(db, ctx, TEST_USER_ID, [pin])


async def test_legacy_credential_uses_one_profile_and_delete_requires_unbind(
    client: AsyncClient, db: AsyncSession
) -> None:
    first, other = await _per_user_tool(db), await _per_user_tool(db)
    first.name, other.name = "주간 일정 조회", "회의실 예약"
    await db.commit()
    credential = await add_credential(db)
    ids = set()
    for tool in (first, other):
        response = await client.put(
            f"{URL}/tool/{tool.id}", json={"credential_id": str(credential.id)}
        )
        assert response.status_code == 200, response.text
        ids.add(UUID(response.json()["profile_id"]))
    assert len(ids) == 1
    deletion = await client.delete(f"/api/credentials/{credential.id}")
    assert deletion.status_code == 409, deletion.text
    resources = deletion.json()["error"]["details"]["resources"]
    assert {r["resource_id"]: r.get("resource_name") for r in resources} == {
        str(first.id): first.name,
        str(other.id): other.name,
    }
    for tool in (first, other):
        assert (await client.delete(f"{URL}/tool/{tool.id}")).status_code == 204
    assert (await client.delete(f"/api/credentials/{credential.id}")).status_code == 204
    assert (
        await db.scalar(select(ConnectionProfile.id).where(ConnectionProfile.id.in_(ids))) is None
    )


@pytest.mark.parametrize("path", ["credentials", "connections"])
async def test_direct_tool_account_shows_the_same_name_on_both_delete_routes(
    client: AsyncClient, db: AsyncSession, path: str
) -> None:
    profile = await _profile(db)
    tool = await add_tool(db, name="회의실 대관 신청")
    tool.credential_id = profile.credential_id
    await db.commit()
    account_id = profile.id if path == "connections" else profile.credential_id
    response = await client.delete(
        f"/api/{path}/{account_id}", headers=await connection_headers(client)
    )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "credential_in_use"
    assert error["details"]["resources"] == [
        {
            "resource_type": "tool",
            "resource_id": str(tool.id),
            "resource_name": tool.name,
            "is_default": True,
        }
    ]
    assert (await client.get(f"/api/connections/{profile.id}")).status_code == 200


async def test_only_own_matching_usable_profile_can_be_chosen(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await _per_user_tool(db)
    url = f"{URL}/tool/{tool.id}"
    for profile in (await _profile(db, owner=OTHER_USER_ID), await _profile(db, status="revoked")):
        response = await client.put(
            url, json={"profile_id": str(profile.id)}, headers=await connection_headers(client)
        )
        assert response.status_code in (404, 409)
    assert await db.scalar(select(ResourceCredentialBinding.id)) is None


async def test_a_revoked_account_cannot_replace_the_default_through_either_binding_api(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await _per_user_tool(db)
    current, revoked = await _profile(db), await _profile(db, status="revoked")
    url = f"{URL}/tool/{tool.id}"
    saved = await client.put(url, json={"credential_id": str(current.credential_id)})
    assert saved.status_code == 200 and saved.json()["profile_id"] == str(current.id)
    for selection in (
        {"profile_id": str(revoked.id)},
        {"credential_id": str(revoked.credential_id)},
    ):
        denied = await client.put(url, json=selection, headers=await connection_headers(client))
        assert denied.status_code == 409
        assert denied.json()["error"]["code"] == "credential_unusable"
    [bound] = (await client.get(URL)).json()
    assert bound["profile_id"] == str(current.id) and bound["is_default"]
    await db.refresh(revoked)
    assert revoked.status == "revoked"


@pytest.mark.parametrize("kind", ["tool", "mcp_server"])
async def test_resumed_execution_keeps_its_original_account(db: AsyncSession, kind: str) -> None:
    from app.authz.connection_pins import pinned_profiles, remember_profiles
    from app.exceptions import AppError
    from app.models.conversation_run import ConversationRun
    from tests.authz.f05_support import (
        CALLER,
        enforce,
        per_user_server,
        per_user_tool,
        require_links,
        run_config,
        secret,
        shared_agent,
    )

    agent = await shared_agent(db)
    resource = await (per_user_tool(db, agent) if kind == "tool" else per_user_server(db, agent))
    await require_links(db, agent)
    mine = f"user:{CALLER}"
    authz = enforce(
        (mine, "can_run", f"agent:{agent.id}"), (mine, "can_use", f"{kind}:{resource.id}")
    )
    bindings = []
    for value in ("kim", "lee"):
        account = await secret(db, CALLER, value)
        profile = ConnectionProfile(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            user_id=CALLER,
            label=value,
            credential_id=account.id,
            definition_key=account.definition_key,
        )
        db.add(profile)
        await db.flush()
        binding = ResourceCredentialBinding(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=CALLER,
            resource_type=kind,
            resource_id=resource.id,
            profile_id=profile.id,
            credential_id=account.id,
            is_default=not bindings,
        )
        db.add(binding)
        bindings.append(binding)
        await db.commit()
    first, second = bindings
    run = ConversationRun()
    start = await run_config(db, agent, authz)
    assert start[0]["profile_id"] == str(first.profile_id)
    remember_profiles(run, start)
    first.is_default = False
    await db.flush()
    second.is_default = True
    await db.commit()
    assert (await run_config(db, agent, authz))[0]["credential_id"] == str(second.credential_id)
    with pinned_profiles(run.metadata_json):
        resumed = await run_config(db, agent, authz)
        assert resumed[0]["credential_id"] == str(first.credential_id)
        await db.delete(first)
        await db.commit()
        with pytest.raises(AppError) as refused:
            await run_config(db, agent, authz)
        assert refused.value.code == "credential_binding_required"
    assert (await run_config(db, agent, authz))[0]["credential_id"] == str(second.credential_id)


def test_connecting_another_resource_keeps_earlier_profile_pins() -> None:
    from app.authz.connection_pins import pinned_profiles, profile_for, remember_profiles
    from app.exceptions import ConflictError
    from app.models.conversation_run import ConversationRun

    run = ConversationRun()
    resource, first, added = uuid4(), uuid4(), uuid4()
    local = {"tool_id": str(resource), "profile_id": str(first)}
    key = "provider:fixture:mail:send"
    remote = {"resource_key": key, "profile_id": str(added)}
    remember_profiles(run, [local])
    remember_profiles(run, [local, remote])
    with pytest.raises(ConflictError):
        remember_profiles(run, [dict(local, profile_id=str(uuid4())), remote])
    with pinned_profiles(run.metadata_json):
        assert profile_for("tool", resource) == first
        assert profile_for("provider", key) == added
    assert profile_for("tool", resource) is None


async def test_scoped_lookups_take_the_execution_account_before_the_default(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    from app.authz.connection_pins import pinned_profiles, remember_profiles
    from app.authz.credential_binding_scope import selected_resources
    from app.models.conversation_run import ConversationRun

    tools = [await _per_user_tool(db), await _per_user_tool(db)]
    first, second = await _profile(db), await _profile(db)
    for tool in tools:
        for profile in (first, second):
            response = await client.put(
                f"{URL}/tool/{tool.id}",
                json={"profile_id": str(profile.id), "is_default": True},
                headers=await connection_headers(client),
            )
            assert response.status_code == 200
    run = ConversationRun()
    remember_profiles(run, [{"tool_id": str(tools[0].id), "profile_id": str(first.id)}])
    with pinned_profiles(run.metadata_json):
        values = await db.execute(
            select(
                ResourceCredentialBinding.resource_id, ResourceCredentialBinding.profile_id
            ).where(selected_resources())
        )
        assert dict(values.tuples().all()) == {tools[0].id: first.id, tools[1].id: second.id}
