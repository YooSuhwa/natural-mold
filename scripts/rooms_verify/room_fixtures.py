"""Initial identities for a fresh Rooms acceptance stack. Room state is created by clients."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this test.

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe
from typing import Any
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from app.auth.password import hash_password
from app.authz.client import CheckQuery, open_client
from app.authz.config import AuthzSettings
from app.authz.tuple_snapshot import load_snapshot
from app.authz.tuple_types import RelationTuple
from app.authz.tuples import expected_tuples
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.agent import Agent
from app.models.model import Model
from app.models.organization import (
    Organization,
    OrganizationMember,
    OrganizationRoleGrant,
    Tenant,
    TenantMember,
)
from app.models.user import User
from pydantic import SecretStr
from room_http import checked, login
from sqlalchemy import select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


def _id(key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"https://moldy.invalid/rooms-3-1/{key}")


def _account(key: str, name: str) -> dict[str, str]:
    return {
        "id": str(_id(key)),
        "name": name,
        "email": f"rooms-{key}@example.org",
        "password": token_urlsafe(24),
    }


async def _insert_identities(db: AsyncSession, state: dict[str, Any]) -> None:
    company = _id("company")
    feature_settings = with_feature({}, PROJECTS_ROOMS, True)
    db.add(
        Tenant(
            id=company,
            name="룸 검증 회사",
            slug="rooms-acceptance",
            secrets_namespace=f"tenants/{company}",
            settings=feature_settings,
        )
    )
    await db.flush()
    state["tenant_id"] = str(company)
    for org_key, name in (("org_id", "기획 조직"), ("other_org_id", "연구 조직")):
        org_id = _id(org_key)
        db.add(
            Organization(
                id=org_id,
                name=name,
                tenant_id=company,
                slug=org_key.replace("_", "-"),
                is_default=org_key == "org_id",
                settings=feature_settings,
            )
        )
        state[org_key] = str(org_id)
    await db.flush()
    for key, name in (("owner", "민지"), ("member", "준호")):
        account = _account(key, name)
        state[key] = account
        db.add(
            User(
                id=_id(key),
                name=name,
                display_name=name,
                email=account["email"],
                hashed_password=hash_password(account["password"]),
                is_super_user=False,
                is_active=True,
                email_verified_at=datetime.now(UTC),
                last_active_org_id=_id("org_id"),
            )
        )
    await db.flush()
    for key in ("owner", "member"):
        db.add(TenantMember(tenant_id=company, user_id=_id(key)))
    await db.flush()
    catalog_query = (
        select(Model.id)
        .where(Model.tenant_id.is_(None), Model.kind == "chat", Model.is_visible.is_(True))
        .order_by((Model.provider == "e2e_scripted").desc(), Model.id)
        .limit(1)
    )
    model_id = (await db.execute(catalog_query)).scalar_one()
    for org_key, prefix, label in (
        ("org_id", "", "기획"),
        ("other_org_id", "other_", "연구"),
    ):
        org_id = _id(org_key)
        for key in ("owner", "member"):
            db.add(OrganizationMember(tenant_id=company, org_id=org_id, user_id=_id(key)))
        await db.flush()
        db.add(
            OrganizationRoleGrant(
                tenant_id=company,
                org_id=org_id,
                principal_type="user",
                principal_id=_id("owner"),
                role="admin",
                granted_by=_id("owner"),
            )
        )
        for mode in ("fixed", "per_user"):
            key = f"{prefix}{mode}_agent_id"
            agent_id = _id(key)
            agent_name = f"{label} {mode} 에이전트"
            db.add(
                Agent(
                    id=agent_id,
                    tenant_id=company,
                    org_id=org_id,
                    user_id=_id("owner"),
                    name=agent_name,
                    runtime_name=f"rooms_{prefix}{mode}",
                    identity_mode=mode,
                    system_prompt="협업방 검증용 에이전트입니다.",
                    model_id=model_id,
                )
            )
            state[key] = str(agent_id)
            state[f"{prefix}{mode}_agent_name"] = agent_name
    await db.flush()


async def _project(auth_env: dict[str, str], tuples: tuple[RelationTuple, ...]) -> None:
    settings = AuthzSettings(
        openfga_api_url=auth_env["OPENFGA_API_URL"],
        openfga_api_token=SecretStr(auth_env["OPENFGA_API_TOKEN"]),
        openfga_store_id=auth_env["OPENFGA_STORE_ID"],
        openfga_model_id=auth_env["OPENFGA_MODEL_ID"],
        openfga_timeout_ms=5000,
    )
    async with open_client(settings) as fga:
        await fga.write(tuples)
        queries: list[CheckQuery] = []
        wanted: list[bool] = []
        for actor in ("owner", "member"):
            user = f"user:{_id(actor)}"
            for org_key in ("org_id", "other_org_id"):
                queries.append(
                    CheckQuery(
                        user=user,
                        relation="can_create_room",
                        object=f"organization:{_id(org_key)}",
                    )
                )
                wanted.append(True)
            for prefix in ("", "other_"):
                for mode in ("fixed", "per_user"):
                    agent_id = _id(f"{prefix}{mode}_agent_id")
                    queries.append(
                        CheckQuery(user=user, relation="can_run", object=f"agent:{agent_id}")
                    )
                    wanted.append(actor == "owner")
        observed = await fga.batch_check(queries, consistency="HIGHER_CONSISTENCY")
        if list(observed) != wanted:
            raise AssertionError(
                "Seeded OpenFGA checks must match the two users' initial permissions"
            )


async def _prepare(database: URL, auth_env: dict[str, str], api_url: str) -> dict[str, Any]:
    state: dict[str, Any] = {}
    engine = create_async_engine(database.set(drivername="postgresql+asyncpg"))
    try:
        async with async_sessionmaker(engine).begin() as db:
            await _insert_identities(db, state)
            snapshot = await load_snapshot(db, tenant_id=_id("company"))
            tuples = expected_tuples(snapshot, now=datetime.now(UTC))
    finally:
        await engine.dispose()
    await _project(auth_env, tuples)
    for key in ("owner", "member"):
        async with httpx.AsyncClient(base_url=api_url, timeout=15, trust_env=False) as client:
            await login(client, state[key], state["org_id"])
            profile = (await checked(client, "GET", "/api/auth/me", 200)).json()
            assert profile["is_super_user"] is False
            orgs = (await checked(client, "GET", "/api/me/organizations", 200)).json()
            assert {org["id"] for org in orgs} == {
                state["org_id"],
                state["other_org_id"],
            }
            assert [org["id"] for org in orgs if org["is_active"]] == [state["org_id"]]
            assert all(("admin" in org["roles"]) == (key == "owner") for org in orgs)
            if key == "owner":
                org_path = f"/api/orgs/{state['org_id']}"
                org = await checked(client, "GET", org_path, 200)
                group_name = "룸 참여 그룹"
                group = await checked(
                    client,
                    "POST",
                    f"{org_path}/groups",
                    201,
                    headers={"If-Match": org.headers["ETag"]},
                    json={"name": group_name},
                )
                state["group_id"] = group.json()["id"]
                state["group_name"] = group_name
    return state


async def set_room_feature(owner: httpx.AsyncClient, state: dict[str, Any], enabled: bool) -> None:
    """Store and read back an explicit Rooms switch as the primary organization's administrator."""
    path = f"/api/orgs/{state['org_id']}/features"
    before = await checked(owner, "GET", path, 200)
    updated = await checked(
        owner,
        "PUT",
        f"{path}/{PROJECTS_ROOMS}",
        200,
        headers={"If-Match": before.headers["etag"]},
        json={"value": enabled},
    )
    persisted = await checked(owner, "GET", path, 200)
    assert updated.headers["etag"] == persisted.headers["etag"]
    for response in (updated, persisted):
        [room] = [item for item in response.json()["features"] if item["key"] == PROJECTS_ROOMS]
        assert room["allowed_above"] is True
        assert room["stored"] is enabled
        assert room["value"] is enabled
        assert room["blocked_by"] == (None if enabled else "organization")


def prepare_fixtures(owner_url: str, auth_env: dict[str, str], api_url: str) -> dict[str, Any]:
    """Run after startup. Keep credentials in the private run directory until its cleanup."""
    database = make_url(owner_url)
    local = {"127.0.0.1", "localhost", "::1"}
    host = database.query.get("host", database.host)
    # The native_postgres harness creates this private socket inside a 0700 directory.
    local_socket = isinstance(host, str) and Path(host).match("/tmp/moldy-agui-pg-*/sock")  # noqa: S108
    if (
        database.get_backend_name() != "postgresql"
        or (host not in local and not local_socket)
        or not (database.database or "").startswith("moldy_e2e_scripted_")
        or urlsplit(api_url).hostname not in local
        or urlsplit(auth_env["OPENFGA_API_URL"]).hostname not in local
    ):
        raise ValueError("Rooms fixture requires a local scripted E2E database, API and OpenFGA")
    return asyncio.run(_prepare(database, auth_env, api_url))
