"""D-07: usage, builder and blueprint routes under legacy, shadow and enforce (9.1, 9.6)."""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import AsyncClient

from app.agent_runtime.builder_v3.nodes import phase8_build
from app.auth.jwt import create_access_token
from app.authz.fake import FakeAuthz
from app.authz.policies import policy_kind
from app.authz.service import AuthzService, ShadowSample
from app.models.builder_session import BuilderSession
from app.routers import (
    account_email_verification,
    account_mail,
    account_recovery,
    agent_blueprints,
    audit,
    auth,
    builder,
    templates,
    usage,
)
from app.schemas.builder import BuilderStatus
from tests.agent_avatar_support import builder_fields, png_bytes
from tests.authz.agent_route_fixture import (
    ME,
    ORG,
    OTHER_USER_ID,
    AgentOwnerStore,
    DownAuthz,
    authz_override,
    enforce,
    seed_agent,
    shadow,
)
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession

OUTFIT_JSON = (
    '{"tint": "#197da4", "shape": "chubby", "top": "antenna", "head": "mailcap",'
    ' "face": "monocle", "neck": "bell", "hand": "leaf-coaster"}'
)

pytestmark = pytest.mark.asyncio
BEARER = {"Authorization": f"Bearer {create_access_token(TEST_USER_ID, sid=TEST_USER_ID)}"}
DRAFT = {"name": "Bot", "name_ko": "봇", "system_prompt": "p", "tools": [], "middlewares": []}


def _no_cap() -> AuthzService:
    return AuthzService(FakeAuthz(), mode="enforce")


def _cap() -> AuthzService:
    return AuthzService(
        FakeAuthz(allowed=frozenset({(ME, "cap_create_agent", ORG)})), mode="enforce"
    )


async def _session(
    *, owner: uuid.UUID = TEST_USER_ID, draft: dict | None = DRAFT, org: uuid.UUID = TEST_ORG_ID
) -> str:
    async with TestSession() as db:
        row = BuilderSession(
            user_id=owner,
            org_id=org,
            tenant_id=TEST_TENANT_ID,
            user_request="r",
            status=BuilderStatus.PREVIEW,
            draft_config=draft,
        )
        db.add(row)
        await db.commit()
        return str(row.id)


async def test_every_d07_route_declares_a_non_legacy_policy():
    modules = (
        account_email_verification,
        account_mail,
        account_recovery,
        agent_blueprints,
        audit,
        auth,
        builder,
        templates,
        usage,
    )
    routers = (*(module.router for module in modules), auth.signup_router)
    kinds = {
        f"{sorted(route.methods)[0]} {route.path}": policy_kind(route.endpoint)
        for router in routers
        for route in router.routes
        if isinstance(route, APIRoute)
    }
    assert len(kinds) == 37
    assert kinds["GET /api/me/usage/daily"] == "SELF"
    assert kinds["GET /api/builder/{session_id}/room-return"] == "PRIVATE"
    assert {k: kind for k, kind in kinds.items() if kind in (None, "LEGACY")} == {}
    assert kinds["POST /api/builder"] == "CAP"
    assert kinds["PUT /api/builder/{session_id}/conversation"] == "PRIVATE"
    assert kinds["GET /api/agents/{agent_id}/usage"] == "RES"
    assert kinds["GET /api/rooms/{room_id}/usage"] == "RES"
    assert {kinds[f"POST /api/auth/{p}"] for p in ("login", "register", "refresh")} == {"PUBLIC"}
    assert {kinds[f"POST /api/auth/register/{p}"] for p in ("confirm", "resend")} == {"PUBLIC"}
    assert {kinds[f"POST /api/auth/password-reset/{p}"] for p in ("request", "confirm")} == {
        "PUBLIC"
    }
    assert {kinds[f"POST /api/auth/me/email-verification/{p}"] for p in ("request", "confirm")} == {
        "SELF"
    }
    assert {kind for route, kind in kinds.items() if "/api/system/account-mail" in route} == {
        "SUPER"
    }


async def test_enforce_agent_usage_without_a_session_is_401(
    raw_client: AsyncClient, raw_test_app: FastAPI
):
    agent_id = await seed_agent(owner=OTHER_USER_ID)
    with authz_override(raw_test_app, enforce()):
        response = await raw_client.get(f"/api/agents/{agent_id}/usage")
    assert response.status_code == 401


async def test_enforce_agent_usage_full_view_needs_can_view_config(
    client: AsyncClient, test_app: FastAPI
):
    agent_id = await seed_agent(owner=OTHER_USER_ID, grant_to_me=True)
    agent = uuid.UUID(agent_id)
    url = f"/api/agents/{agent_id}/usage"
    with authz_override(test_app, enforce((ME, "can_run", agent), (ME, "can_view_config", agent))):
        assert (await client.get(url, headers=BEARER)).status_code == 200
    with authz_override(test_app, enforce((ME, "can_run", agent))):
        runner = await client.get(url, headers=BEARER)
    with authz_override(test_app, enforce()):
        hidden = await client.get(url, headers=BEARER)
    with authz_override(test_app, AuthzService(DownAuthz(), mode="enforce")):
        down = await client.get(url, headers=BEARER)
    assert runner.status_code == 200 and runner.json()["total_tokens"] == 0
    assert hidden.status_code == 404 and hidden.json()["error"]["code"] == "AGENT_NOT_FOUND"
    assert down.status_code == 503


async def test_shadow_agent_usage_answers_legacy_and_samples(
    client: AsyncClient, test_app: FastAPI
):
    agent_id = await seed_agent(owner=TEST_USER_ID)
    samples: list[ShadowSample] = []
    with authz_override(test_app, shadow(samples)):
        response = await client.get(f"/api/agents/{agent_id}/usage", headers=BEARER)
    assert response.status_code == 200
    assert [(s.permission, s.obj) for s in samples] == [("can_view_config", f"agent:{agent_id}")]


async def test_enforce_builder_start_and_binding_need_the_capability(
    client: AsyncClient, test_app: FastAPI
):
    session_id = await _session()
    with authz_override(test_app, _no_cap()):
        start = await client.post("/api/builder", json={"user_request": "x"})
        binding = await client.put(f"/api/builder/{session_id}/conversation")
        blueprint = await client.post(f"/api/agent-blueprints/{uuid.uuid4()}/create-agent", json={})
    for response in (start, binding, blueprint):
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "capability_required"
    with authz_override(test_app, _cap()):
        assert (await client.post("/api/builder", json={"user_request": "x"})).status_code == 201


async def test_enforce_other_users_builder_session_stays_404(
    client: AsyncClient, test_app: FastAPI
):
    session_id = await _session(owner=OTHER_USER_ID)
    with authz_override(test_app, _cap()):
        responses = [
            await client.get(f"/api/builder/{session_id}"),
            await client.put(f"/api/builder/{session_id}/conversation"),
            await client.put(
                f"/api/builder/{session_id}/avatar",
                data=builder_fields(str(uuid.uuid4()), 1, OUTFIT_JSON),
                files={"file": ("avatar.png", png_bytes(), "image/png")},
            ),
        ]
    assert {r.status_code for r in responses} == {404}
    assert {r.json()["error"]["code"] for r in responses} == {"SESSION_NOT_FOUND"}


async def test_my_builder_session_in_another_org_rejects_the_avatar_upload(
    client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch, tmp_path
):
    from app.config import settings

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    session_id = await _session(org=uuid.UUID("00000000-0000-0000-0000-0000000000f2"))

    async def upload():
        return await client.put(
            f"/api/builder/{session_id}/avatar",
            data=builder_fields(str(uuid.uuid4()), 1, OUTFIT_JSON),
            files={"file": ("avatar.png", png_bytes(), "image/png")},
        )

    legacy = await upload()
    with authz_override(test_app, _cap()):
        enforced = await upload()
    for response in (legacy, enforced):
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "SESSION_NOT_FOUND"
    assert not (tmp_path / "_builder").exists()


async def test_shadow_builder_start_answers_legacy_and_samples_the_capability(
    client: AsyncClient, test_app: FastAPI
):
    samples: list[ShadowSample] = []
    with authz_override(test_app, shadow(samples)):
        response = await client.post("/api/builder", json={"user_request": "x"})
    assert response.status_code == 201
    assert [(s.permission, s.obj) for s in samples] == [("cap_create_agent", ORG)]


async def test_enforce_graph_finalization_publishes_owner_tuples_before_success(monkeypatch):
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(phase8_build, "async_session_factory", TestSession)
    from tests.test_builder_router import _seed

    async with TestSession() as db:
        await _seed(db)
    session_id = await _session()
    store = AgentOwnerStore()
    monkeypatch.setattr("app.authz.runtime._current", AuthzService(store, mode="enforce"))
    agent_id, error = await phase8_build._confirm_and_create_agent(
        {
            "session_id": session_id,
            "user_id": str(TEST_USER_ID),
            "org_id": str(TEST_ORG_ID),
            "tenant_id": str(TEST_TENANT_ID),
        }
    )
    assert error is None and agent_id is not None
    agent = f"agent:{agent_id}"
    assert (ME, "owner", agent) in {(t.user, t.relation, t.object) for t in store.stored()}
