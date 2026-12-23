"""D-01: conversation-family route policies and agent re-checks (plan 9.3)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import select

from app.authz import runtime
from app.authz.policies import PRIVATE, RES, policy_kind, policy_of
from app.authz.runtime import get_authz
from app.authz.service import AuthzService, ShadowSample, Verdict
from app.config import settings
from app.main import create_app
from app.models.conversation import Conversation
from tests.authz.authz_service_testkit import RecordingClient
from tests.conftest import TEST_USER_ID, TestSession
from tests.feature_setting_helpers import company_default_on
from tests.test_conversations_router import _seed_agent
from tests.test_trace_debug_api import _seed_conversation, _seed_trace

DOMAIN_MODULES = {
    f"app.routers.{name}"
    for name in [
        "artifacts",
        "conversation_ag_ui_commands",
        "conversation_ag_ui_v1_read",
        "conversation_child_tasks",
        "conversation_crud",
        "conversation_files",
        "conversation_followup",
        "conversation_pinned_summaries",
        "conversation_run_inputs",
        "conversation_run_management",
        "conversation_run_steers",
        "conversation_side_chats",
        "conversation_traces",
        "conversation_transcript",
        "feedback",
        "mcp_apps",
        "memory",
        "shares",
        "uploads",
    ]
}
SHARE_TOKEN_ROUTES = {
    "/api/shares/{share_token}",
    "/api/shares/{share_token}/messages",
    "/api/shares/{share_token}/artifacts",
    "/api/shares/{share_token}/artifacts/{artifact_id}",
    "/api/shares/{share_token}/artifacts/{artifact_id}/content",
    "/api/shares/{share_token}/artifacts/{artifact_id}/download",
}
MEMORY_ROUTE = "/api/agents/{agent_id}/memory-settings"
SETTINGS_TEST_ROUTE = "/api/agents/{agent_id}/conversations/settings-test"
RES_ROUTES = {MEMORY_ROUTE, SETTINGS_TEST_ROUTE}
USER = f"user:{TEST_USER_ID}"


def _expected(path: str) -> str:
    if path in SHARE_TOKEN_ROUTES:
        return "SHARE_TOKEN"
    return "RES" if path in RES_ROUTES else "PRIVATE"


def test_conversation_family_routes_declare_their_plan_policy(monkeypatch) -> None:
    monkeypatch.setattr(settings, "e2e_test_helpers_enabled", True)
    app = create_app()
    family = [
        route
        for route in app.routes
        if isinstance(route, APIRoute) and route.endpoint.__module__ in DOMAIN_MODULES
    ]
    assert {route.endpoint.__module__ for route in family} == DOMAIN_MODULES
    routes = [
        (method, route.path, policy_kind(route.endpoint))
        for route in family
        for method in route.methods
    ]
    artifact = "/api/artifacts/{artifact_id}"
    proposal = artifact + "/proposals/{proposal_id}"
    private_artifacts = {
        ("POST", artifact + "/edit-sessions"),
        ("DELETE", artifact + "/edit-sessions/{session_id}"),
        ("POST", artifact + "/file-proposals"),
        ("GET", artifact + "/versions/{version_id}/resources"),
        ("GET", artifact + "/edit-fields"),
        ("POST", artifact + "/field-proposals"),
        ("GET", artifact + "/versions"),
        ("GET", artifact + "/versions/{version_id}/fields"),
        ("POST", artifact + "/proposals"),
        ("GET", proposal),
        ("DELETE", proposal),
        ("GET", proposal + "/preview"),
        ("POST", proposal + "/commit"),
    }
    documents = {
        ("POST", "/api/documents/working-copies"),
        ("GET", "/api/documents/capabilities"),
        ("GET", "/api/documents/attachments"),
    }
    policies = {
        (method, r.path): policy_of(r.endpoint)
        for r in app.routes
        if isinstance(r, APIRoute)
        for method in r.methods
    }
    for verb in ("GET", "PUT"):
        assert policies[verb, "/api/agents/{agent_id}/team-policy"] == RES(
            "agent", "can_edit", param="agent_id", min_visible="can_run"
        )
    for operation in private_artifacts:
        assert policies[operation] == PRIVATE("conversation_artifacts", param="artifact_id")
    for operation in documents:
        assert policies[operation] == PRIVATE("message_attachments")
    assert policies["GET", "/api/uploads/{upload_id}/metadata"] == PRIVATE(
        "message_attachments", param="upload_id"
    )
    for operation in ("generate-office", "generate-hwpx", "convert", "convert/cancel"):
        assert policies["POST", f"/api/documents/{operation}"] == PRIVATE("conversations")
    for verb in ("GET", "PUT", "DELETE"):
        assert policies[verb, "/api/conversations/{conversation_id}/working-document"] == PRIVATE(
            "conversations", param="conversation_id"
        )
    conversation = "/api/conversations/{conversation_id}"
    protocol = conversation + "/ag-ui"
    scoped_routes = {
        ("GET", conversation + "/message-origins"),
        ("GET", conversation + "/team-messages"),
        ("POST", conversation + "/team-messages/{team_id}/{question_id}/decision"),
        ("GET", conversation + "/messages/{message_id}/evidence"),
        ("GET", conversation + "/runs/{run_id}/documents"),
        ("POST", protocol + "/runs"),
        ("GET", protocol + "/snapshot"),
        ("GET", protocol + "/stream"),
        ("GET", protocol + "/events"),
        ("GET", protocol + "/history-page"),
        ("GET", protocol + "/turn-delta"),
        ("GET", protocol + "/runs/{public_run_id:path}/stream"),
        ("GET", protocol + "/runs/{public_run_id:path}/events"),
        ("GET", conversation + "/runs/{run_id}/mcp-apps/{tool_call_id:path}"),
    }
    declared = {
        (method, route.path): policy_of(route.endpoint)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods
        if (method, route.path) in scoped_routes
    }
    assert declared == dict.fromkeys(
        scoped_routes, PRIVATE("conversations", param="conversation_id")
    )
    assert [r for r in routes if r[2] != _expected(r[1])] == []
    memory = next(r for r in app.routes if isinstance(r, APIRoute) and r.path == MEMORY_ROUTE)
    assert policy_of(memory.endpoint) == RES(
        "agent", "can_edit", param="agent_id", min_visible="can_run"
    )


@pytest.fixture
def install(test_app: FastAPI, monkeypatch) -> Iterator:
    """Swap the process service for both route (get_authz) and service-level checks."""

    def _install(service: AuthzService) -> AuthzService:
        test_app.dependency_overrides[get_authz] = lambda: service
        monkeypatch.setattr(runtime, "_current", service)
        return service

    yield _install
    test_app.dependency_overrides.pop(get_authz, None)


def _service(
    mode: str,
    allowed: Iterable[tuple[str, str, str]] = (),
    *,
    unavailable: bool = False,
    samples: list[ShadowSample] | None = None,
) -> AuthzService:
    hook = samples.append if samples is not None else None
    client = RecordingClient(allowed=frozenset(allowed), unavailable=unavailable)
    return AuthzService(client, mode=mode, shadow_hook=hook)  # type: ignore[arg-type]


def _code(response) -> str:
    return response.json()["error"]["code"]


@pytest.mark.asyncio
async def test_create_conversation_enforces_agent_can_run(client: AsyncClient, install) -> None:
    agent_id, _ = await _seed_agent()
    obj = f"agent:{agent_id}"
    install(_service("enforce"))
    denied = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "x"})
    assert denied.status_code == 404 and _code(denied) == "AGENT_NOT_FOUND"
    install(_service("enforce", {(USER, "can_run", obj)}))
    allowed = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "x"})
    assert allowed.status_code == 201
    listed = await client.get(f"/api/agents/{agent_id}/conversations")
    assert [row["title"] for row in listed.json()] == ["x"]


@pytest.mark.asyncio
async def test_create_conversation_fails_closed_when_openfga_is_down(
    client: AsyncClient, install
) -> None:
    agent_id, _ = await _seed_agent()
    install(_service("enforce", unavailable=True))
    response = await client.post(f"/api/agents/{agent_id}/conversations/draft")
    assert response.status_code == 503 and _code(response) == "authz_unavailable"


@pytest.mark.asyncio
async def test_shadow_answers_legacy_and_records_the_run_sample(
    client: AsyncClient, install
) -> None:
    agent_id, _ = await _seed_agent()
    samples: list[ShadowSample] = []
    install(_service("shadow", samples=samples))
    response = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "s"})
    assert response.status_code == 201
    assert [(s.permission, s.obj, s.legacy) for s in samples] == [
        ("can_run", f"agent:{agent_id}", Verdict.ALLOW)
    ]


@pytest.mark.asyncio
async def test_legacy_mode_records_nothing(client: AsyncClient, install) -> None:
    agent_id, _ = await _seed_agent()
    samples: list[ShadowSample] = []
    install(_service("legacy", samples=samples))
    response = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "l"})
    assert response.status_code == 201 and samples == []


@pytest.mark.asyncio
async def test_debug_traces_require_agent_view_config(client: AsyncClient, install) -> None:
    conversation_id = await _seed_conversation()
    await _seed_trace(conversation_id)
    url = f"/api/conversations/{conversation_id}/debug/traces"
    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        agent_obj = f"agent:{conversation.agent_id}"
    install(_service("enforce"))
    hidden = await client.get(url)
    assert hidden.status_code == 404 and _code(hidden) == "AGENT_NOT_FOUND"
    install(_service("enforce", {(USER, "can_run", agent_obj)}))
    forbidden = await client.get(url)
    assert forbidden.status_code == 403 and _code(forbidden) == "permission_required"
    assert forbidden.json()["error"]["details"]["required"] == "can_view_config"
    install(
        _service("enforce", {(USER, "can_run", agent_obj), (USER, "can_view_config", agent_obj)})
    )
    assert (await client.get(url)).status_code == 200
    assert (await client.get(f"/api/conversations/{conversation_id}/traces")).status_code == 200


@pytest.mark.asyncio
async def test_agent_memory_settings_require_can_edit(client: AsyncClient, install) -> None:
    agent_id, _ = await _seed_agent()
    obj, url = f"agent:{agent_id}", f"/api/agents/{agent_id}/memory-settings"
    install(_service("enforce", {(USER, "can_run", obj)}))
    forbidden = await client.patch(url, json={"memory_policy_override": "auto"})
    assert forbidden.status_code == 403 and _code(forbidden) == "permission_required"
    install(_service("enforce", {(USER, "can_run", obj), (USER, "can_edit", obj)}))
    current = await client.get(url)
    assert current.status_code == 200
    assert current.json()["memory_policy_override"] == "inherit"


@pytest.mark.asyncio
async def test_agent_memory_settings_shadow_legacy_verdict_hides_foreign_agent(
    client: AsyncClient, install
) -> None:
    agent_id, _ = await _seed_agent(user_id=uuid.uuid4(), user_email="other@test.com")
    samples: list[ShadowSample] = []
    install(_service("shadow", samples=samples))
    response = await client.get(f"/api/agents/{agent_id}/memory-settings")
    assert response.status_code == 404 and _code(response) == "AGENT_NOT_FOUND"
    assert [(s.permission, s.legacy) for s in samples] == [("can_edit", Verdict.NOT_FOUND)]


def _run_input(conversation_id: str, *, operation: str = "send") -> dict:
    config = {"operation": operation}
    if operation in {"edit", "regenerate"}:
        config.update(checkpointId=str(uuid.uuid4()), expectedHead=str(uuid.uuid4()))
    return {
        "threadId": conversation_id,
        "runId": str(uuid.uuid4()),
        "protocolVersion": "1.0",
        "messages": (
            [{"id": "user1", "role": "user", "content": "hi"}] if operation != "regenerate" else []
        ),
        "forwardedProps": {"moldy": config},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "operation"),
    [
        ("ag-ui/runs", "send"),
        ("ag-ui/runs", "regenerate"),
        ("side-chats", None),
        ("run-inputs/resume", None),
    ],
)
async def test_run_continuations_recheck_agent_can_run(
    client: AsyncClient, install, suffix: str, operation: str | None
) -> None:
    agent_id, _ = await _seed_agent()
    created = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "c"})
    conversation_id = created.json()["id"]
    install(_service("enforce"))
    url = f"/api/conversations/{conversation_id}/{suffix}"
    body = _run_input(conversation_id, operation=operation) if operation else None
    response = await client.post(url, json=body)
    assert response.status_code == 404 and _code(response) == "AGENT_NOT_FOUND"


async def _conversation_count(agent_id: uuid.UUID) -> int:
    async with TestSession() as db:
        rows = await db.scalars(select(Conversation.id).where(Conversation.agent_id == agent_id))
        return len(list(rows))


@pytest.mark.asyncio
async def test_steer_rechecks_revoked_agent_run_permission(
    client: AsyncClient, install, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    company_default_on(monkeypatch)
    agent_id, _ = await _seed_agent()
    created = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "c"})
    conversation_id = created.json()["id"]
    install(_service("enforce"))
    body = _run_input(conversation_id, operation="steer")
    request_id = body["runId"]
    body.update(
        runId=f"mctl1:steer:{request_id}",
        messages=[],
        state={},
        tools=[],
        context=[],
        forwardedProps={
            "moldy": {
                "operation": "steer",
                "requestId": request_id,
                "targetRunId": str(uuid.uuid4()),
                "text": "keep going",
            }
        },
    )
    denied = await client.post(f"/api/conversations/{conversation_id}/ag-ui/runs", json=body)
    assert denied.status_code == 404
    receipts = await client.get(f"/api/conversations/{conversation_id}/steers")
    assert receipts.json() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "body"),
    [
        ("conversations", {"title": "x"}),
        ("conversations/draft", None),
    ],
)
async def test_denied_create_never_writes_a_conversation(
    client: AsyncClient, install, suffix: str, body
) -> None:
    agent_id, _ = await _seed_agent()
    install(_service("enforce"))
    response = await client.post(f"/api/agents/{agent_id}/{suffix}", json=body)
    assert response.status_code == 404 and _code(response) == "AGENT_NOT_FOUND"
    assert await _conversation_count(agent_id) == 0


@pytest.mark.asyncio
async def test_denied_side_chat_never_writes_a_conversation(client: AsyncClient, install) -> None:
    agent_id, _ = await _seed_agent()
    created = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "p"})
    install(_service("enforce"))
    response = await client.post(f"/api/conversations/{created.json()['id']}/side-chats")
    assert response.status_code == 404 and _code(response) == "AGENT_NOT_FOUND"
    assert await _conversation_count(agent_id) == 1


@pytest.mark.asyncio
async def test_route_override_reaches_service_level_run_check(
    client: AsyncClient, test_app: FastAPI
) -> None:
    """Only ``get_authz`` is overridden: prepare_executable_conversation must still use it."""
    agent_id, _ = await _seed_agent()
    created = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "o"})
    test_app.dependency_overrides[get_authz] = lambda: _service("enforce")
    try:
        conversation_id = created.json()["id"]
        response = await client.post(
            f"/api/conversations/{conversation_id}/ag-ui/runs",
            json=_run_input(conversation_id),
        )
    finally:
        test_app.dependency_overrides.pop(get_authz, None)
    assert response.status_code == 404 and _code(response) == "AGENT_NOT_FOUND"
