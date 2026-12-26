"""Multi-user isolation matrix — User B must not observe User A's data.

ADR-016 §6 — every owner-scoped resource MUST 404 (not 403) when accessed
across users so the response shape doesn't leak existence (enumeration
oracle).

Each scenario uses two real cookie sessions against the unmodified app
(``raw_client``) to exercise the full JWT + service-layer ownership
filter path.
"""

from __future__ import annotations

import uuid
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import select

from app.dependencies import owned_conversation
from app.models.agent import Agent
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, AuthSession, TestSession, register_session


async def _seed_default_model() -> str:
    """Insert a default Model row directly (POST /api/models is super-only)."""

    async with TestSession() as db:
        existing = (await db.execute(select(Model))).scalar_one_or_none()
        if existing:
            return str(existing.id)
        m = Model(
            provider="openai",
            model_name="gpt-4o",
            display_name="GPT-4o",
            is_default=True,
        )
        db.add(m)
        await db.commit()
        await db.refresh(m)
        return str(m.id)


_Session = AuthSession


async def _register(client: AsyncClient, *, email: str, super_first: bool = False) -> AuthSession:
    """Register a fresh user. ``super_first=True`` lets the first user be admin."""

    return await register_session(
        client,
        email=email,
        name=email[:5],
        super_first=super_first,
        clear_cookies=True,
    )


def _apply(client: AsyncClient, sess: AuthSession) -> None:
    """Replace the client's cookies with this session's. Idempotent."""

    sess.apply(client)


async def _make_agent(
    client: AsyncClient,
    sess: _Session,
    model_id: str,
    *,
    identity_mode: str = "per_user",
) -> str:
    _apply(client, sess)
    resp = await client.post(
        "/api/agents",
        json={
            "name": "Owned Agent",
            "system_prompt": "hi",
            "model_id": model_id,
            "identity_mode": identity_mode,
        },
        headers=sess.headers(),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_user_b_cannot_get_user_a_agent(raw_client: AsyncClient):
    model_id = await _seed_default_model()
    a = await _register(raw_client, email="a@test.com")
    b = await _register(raw_client, email="b@test.com")
    agent_id = await _make_agent(raw_client, a, model_id)

    _apply(raw_client, b)
    resp = await raw_client.get(f"/api/agents/{agent_id}")
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_user_b_cannot_modify_user_a_agent(raw_client: AsyncClient):
    model_id = await _seed_default_model()
    a = await _register(raw_client, email="a@test.com")
    b = await _register(raw_client, email="b@test.com")
    agent_id = await _make_agent(raw_client, a, model_id)
    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        assert agent is not None
        conversation = Conversation(
            agent_id=agent.id,
            user_id=agent.user_id,
            org_id=agent.org_id,
            tenant_id=agent.tenant_id,
            agent_name_snapshot=agent.name,
            last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
        )
        db.add(conversation)
        await db.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            agent_id=agent.id,
            user_id=agent.user_id,
            source="chat",
            status="queued",
            is_active=True,
        )
        db.add(run)
        await db.commit()
        conversation_id = conversation.id
        run_id = run.id

    _apply(raw_client, b)
    upd = await raw_client.put(
        f"/api/agents/{agent_id}",
        json={"name": "Hijack"},
        headers=b.headers(),
    )
    assert upd.status_code == 404

    delete = await raw_client.delete(f"/api/agents/{agent_id}", headers=b.headers())
    missing = await raw_client.delete(f"/api/agents/{uuid.uuid4()}", headers=b.headers())
    assert delete.status_code == missing.status_code == 404
    assert delete.json() == missing.json()

    async with TestSession() as db:
        agent = await db.get(Agent, uuid.UUID(agent_id))
        conversation = await db.get(Conversation, conversation_id)
        run = await db.get(ConversationRun, run_id)
        audits = tuple(
            await db.scalars(
                select(AuditEvent.id).where(
                    AuditEvent.action == "agent.archive",
                    AuditEvent.target_id == agent_id,
                )
            )
        )
        assert agent is not None and conversation is not None and run is not None
        assert (agent.archived_at, conversation.queue_paused, run.status, run.cancel_reason) == (
            None,
            False,
            "queued",
            None,
        )
        assert audits == ()


@pytest.mark.asyncio
async def test_agent_list_is_per_user(raw_client: AsyncClient):
    model_id = await _seed_default_model()
    a = await _register(raw_client, email="a@test.com")
    b = await _register(raw_client, email="b@test.com")
    await _make_agent(raw_client, a, model_id)

    _apply(raw_client, b)
    resp = await raw_client.get("/api/agents")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_user_b_cannot_modify_user_a_trigger(raw_client: AsyncClient):
    model_id = await _seed_default_model()
    a = await _register(raw_client, email="a@test.com")
    b = await _register(raw_client, email="b@test.com")
    agent_id = await _make_agent(raw_client, a, model_id, identity_mode="fixed")

    _apply(raw_client, a)
    create = await raw_client.post(
        f"/api/agents/{agent_id}/triggers",
        json={
            "trigger_type": "interval",
            "schedule_config": {"interval_minutes": 60},
            "input_message": "hello",
        },
        headers=a.headers(),
    )
    assert create.status_code == 201, create.text
    trigger_id = create.json()["id"]

    _apply(raw_client, b)
    upd = await raw_client.put(
        f"/api/agents/{agent_id}/triggers/{trigger_id}",
        json={"status": "paused"},
        headers=b.headers(),
    )
    assert upd.status_code == 404
    delete = await raw_client.delete(
        f"/api/agents/{agent_id}/triggers/{trigger_id}", headers=b.headers()
    )
    assert delete.status_code == 404

    resp = await raw_client.get("/api/triggers", headers=b.headers())
    assert resp.status_code == 200
    assert resp.json() == []

    upd = await raw_client.patch(
        f"/api/triggers/{trigger_id}",
        json={"status": "paused"},
        headers=b.headers(),
    )
    assert upd.status_code == 404

    runs = await raw_client.get(f"/api/triggers/{trigger_id}/runs", headers=b.headers())
    assert runs.status_code == 404

    delete = await raw_client.delete(f"/api/triggers/{trigger_id}", headers=b.headers())
    assert delete.status_code == 404


@pytest.mark.asyncio
async def test_regular_user_cannot_list_system_credentials(raw_client: AsyncClient):
    a = await _register(raw_client, email="a@test.com")
    _apply(raw_client, a)
    resp = await raw_client.get("/api/system-credentials")
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_regular_user_cannot_create_system_credentials(raw_client: AsyncClient):
    a = await _register(raw_client, email="a@test.com")
    _apply(raw_client, a)
    resp = await raw_client.post(
        "/api/system-credentials",
        json={
            "definition_key": "anthropic",
            "name": "rogue system",
            "data": {"api_key": "k"},
        },
        headers=a.headers(),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_super_user_can_list_system_credentials(raw_client: AsyncClient):
    """First user with ``allow_first_user_as_admin=True`` is super_user."""

    super_user = await _register(raw_client, email="boss@test.com", super_first=True)
    _apply(raw_client, super_user)
    resp = await raw_client.get("/api/system-credentials")
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_regular_user_cannot_create_model(raw_client: AsyncClient):
    a = await _register(raw_client, email="a@test.com")
    _apply(raw_client, a)
    resp = await raw_client.post(
        "/api/models",
        json={
            "provider": "openai",
            "model_name": "gpt-4o",
            "display_name": "rogue",
        },
        headers=a.headers(),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_user_b_cannot_read_user_a_agent_usage(raw_client: AsyncClient):
    model_id = await _seed_default_model()
    a = await _register(raw_client, email="a@test.com")
    b = await _register(raw_client, email="b@test.com")
    agent_id = await _make_agent(raw_client, a, model_id)

    _apply(raw_client, b)
    resp = await raw_client.get(f"/api/agents/{agent_id}/usage")
    if resp.status_code == 200:
        body = resp.json()
        assert body.get("total_tokens", 0) == 0
        assert body.get("total_cost", 0) == 0
    else:
        assert resp.status_code == 404


@pytest.mark.asyncio
async def test_user_b_cannot_modify_user_a_conversation(raw_client: AsyncClient):
    """Synthesize a conversation row owned by A; B's PATCH/DELETE → 404."""

    from app.models.conversation import Conversation

    model_id = await _seed_default_model()
    a = await _register(raw_client, email="a@test.com")
    b = await _register(raw_client, email="b@test.com")
    agent_id = await _make_agent(raw_client, a, model_id)

    async with TestSession() as db:
        conv = Conversation(
            id=uuid.uuid4(),
            agent_id=uuid.UUID(agent_id),
            title="t",
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            agent_name_snapshot="Fixture agent",
            last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
        )
        db.add(conv)
        await db.commit()
        conv_id = str(conv.id)

    _apply(raw_client, b)
    upd = await raw_client.patch(
        f"/api/conversations/{conv_id}",
        json={"title": "hijack"},
        headers=b.headers(),
    )
    assert upd.status_code == 404
    delete = await raw_client.delete(f"/api/conversations/{conv_id}", headers=b.headers())
    assert delete.status_code == 404


@pytest.mark.asyncio
async def test_user_b_cannot_touch_user_a_conversation_surfaces(
    raw_client: AsyncClient, raw_test_app: FastAPI, monkeypatch
):
    """BE-D1 gate matrix — every ``owned_conversation``-guarded route → 404 for B.

    Locks the routes converted in PR #292 (runs/active, runs/{id}, share,
    followup, read, switch-branch) so dropping the dependency from a route
    decorator/signature regresses loudly instead of opening an IDOR.
    """

    from app.models.conversation import Conversation

    model_id = await _seed_default_model()
    a = await _register(raw_client, email="conv-a@test.com")
    b = await _register(raw_client, email="conv-b@test.com")
    agent_id = await _make_agent(raw_client, a, model_id)

    async with TestSession() as db:
        owner_agent = await db.get(Agent, uuid.UUID(agent_id))
        assert owner_agent is not None
        conv = Conversation(
            id=uuid.uuid4(),
            agent_id=uuid.UUID(agent_id),
            title="t",
            org_id=owner_agent.org_id,
            tenant_id=owner_agent.tenant_id,
            user_id=owner_agent.user_id,
            agent_name_snapshot="Fixture agent",
            last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
        )
        db.add(conv)
        await db.commit()
        conv_id = str(conv.id)

    run_id = "00000000-0000-0000-0000-0000000000aa"

    _apply(raw_client, a)
    owner_resp = await raw_client.get(f"/api/conversations/{conv_id}/runs/active")
    assert owner_resp.status_code == 200

    from app.config import settings
    from app.models.document_editing import DocumentConversionCancellation

    path = "/api/documents/convert/cancel"
    key = (uuid.UUID(conv_id), uuid.uuid4())
    cancel = {"target_conversation_id": conv_id, "request_id": str(key[1])}
    assert (await raw_client.post(path, json=cancel)).status_code == 403
    _apply(raw_client, b)
    denied = await raw_client.post(path, json=cancel, headers=b.headers())
    assert denied.status_code == 404
    async with TestSession() as db:
        assert await db.get(DocumentConversionCancellation, key) is None
    _apply(raw_client, a)
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    assert (await raw_client.post(path, json=cancel, headers=a.headers())).status_code == 503
    async with TestSession() as db:
        assert await db.get(DocumentConversionCancellation, key) is None
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    allowed = await raw_client.post(path, json=cancel, headers=a.headers())
    assert allowed.status_code == 200 and allowed.json() == {"canceled": True}
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    assert (await raw_client.post(path, json=cancel, headers=a.headers())).json() == allowed.json()
    _apply(raw_client, b)
    assert (await raw_client.post(path, json=cancel, headers=b.headers())).status_code == 404
    for route in raw_test_app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/conversations/"):
            continue
        if not any(dep.call is owned_conversation for dep in route.dependant.dependencies):
            continue
        params = dict.fromkeys(route.param_convertors, run_id)
        params["conversation_id"] = conv_id
        url = route.path_format.format_map(params)
        for method in route.methods:
            if method not in {"GET", "HEAD", "OPTIONS"}:
                denied = await raw_client.request(method, url)
                assert denied.status_code == 403, (method, url, denied.text)
            hidden = await raw_client.request(method, url, headers=b.headers())
            assert hidden.status_code == 404, (method, url, hidden.text)
            assert hidden.json()["error"]["code"] == "CONVERSATION_NOT_FOUND", (method, url)

    get_cases = [
        f"/api/conversations/{conv_id}/runs/active",
        f"/api/conversations/{conv_id}/runs/{run_id}",
        f"/api/conversations/{conv_id}/ag-ui/snapshot",
        f"/api/conversations/{conv_id}/ag-ui/history-page",
        f"/api/conversations/{conv_id}/runs/{run_id}/steers",
        f"/api/conversations/{conv_id}/steers",
        f"/api/conversations/{conv_id}/inbox",
        f"/api/conversations/{conv_id}/share",
        f"/api/conversations/{conv_id}/messages",
        f"/api/conversations/{conv_id}/independent-jobs/{uuid.uuid4()}/progress",
    ]
    for url in get_cases:
        resp = await raw_client.get(url)
        assert resp.status_code == 404, url
        assert resp.json()["error"]["code"] == "CONVERSATION_NOT_FOUND", url

    post_cases = [
        (
            f"/api/conversations/{conv_id}/ag-ui/runs",
            ag_ui_run_input(conv_id),
        ),
        (f"/api/conversations/{conv_id}/followup-suggestion", None),
        (f"/api/conversations/{conv_id}/read", None),
        (
            f"/api/conversations/{conv_id}/messages/switch-branch",
            {"checkpoint_id": "cp-1"},
        ),
    ]
    for url, payload in post_cases:
        resp = await raw_client.post(url, json=payload, headers=b.headers())
        assert resp.status_code == 404, url
        assert resp.json()["error"]["code"] == "CONVERSATION_NOT_FOUND", url

    invalid_body = await raw_client.patch(
        f"/api/conversations/{conv_id}",
        json={"title": 12345},
        headers=b.headers(),
    )
    assert invalid_body.status_code == 404
    assert invalid_body.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"

    artifact_delete = await raw_client.delete(
        f"/api/conversations/{conv_id}/artifacts/{uuid.uuid4()}",
        headers=b.headers(),
    )
    assert artifact_delete.status_code == 404
    assert artifact_delete.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"


_INLINE_CONVERSATION_ACCESS = {
    "list_message_origins",
    "team_messages",
    "decide_team_message",
    "get_conversation_detail",
    "delete_conversation",
    "revoke_share",
    "read_conversation_goal",
    "put_conversation_goal",
    "change_conversation_goal_state",
    "read_goal_history_reference",
    "download_goal_evidence",
    "list_conversation_child_tasks",
    "cancel_conversation_child_task",
    "wait_for_conversation_child_task",
    "create_side_chat",
    "save_side_chat",
    "list_jobs",
    "job_progress",
    "create_job",
    "cancel_job",
    "cancel_conversation_run",
    "list_conversation_run_inputs",
    "edit_conversation_run_input",
    "delete_conversation_run_input",
    "promote_conversation_run_input",
    "reorder_conversation_run_inputs",
    "resume_conversation_run_inputs",
    "get_tool_connection_wait",
    "check_tool_connection_wait",
    "cancel_tool_connection_wait",
    "post_ag_ui_run",
    "read_snapshot",
    "read_history_page",
    "read_turn_delta",
    "attach_by_query",
    "attach_by_path",
    "read_events_by_query",
    "read_events_by_path",
    "read_mcp_app_widget_result",
    "execute_mcp_apps_command",
}


def test_conversation_routes_declare_an_ownership_gate_or_reviewed_inline_scope(
    raw_test_app: FastAPI,
) -> None:
    inline = [
        route
        for route in raw_test_app.routes
        if isinstance(route, APIRoute)
        and route.path.startswith("/api/conversations/{conversation_id}")
        and not any(dep.call is owned_conversation for dep in route.dependant.dependencies)
    ]
    assert {route.endpoint.__name__ for route in inline} == _INLINE_CONVERSATION_ACCESS
    assert len(inline) == len(_INLINE_CONVERSATION_ACCESS)


async def test_only_operator_can_change_a_system_key_end_date(raw_client: AsyncClient) -> None:
    operator = await _register(raw_client, email="expiry-operator@example.com", super_first=True)
    _apply(raw_client, operator)
    end = (_fixture_datetime.now(_FIXTURE_UTC).date() + timedelta(days=7)).isoformat()
    response = await raw_client.post(
        "/api/system-credentials",
        json={
            "name": "fixture",
            "definition_key": "openai",
            "data": {"api_key": "expiry-fixture"},
            "expires_on": end,
        },
        headers=operator.headers(),
    )
    assert response.status_code == 201, response.text
    assert response.json()["expires_on"] == end
    assert "expiry-fixture" not in response.text
    path = f"/api/system-credentials/{response.json()['id']}"
    member = await _register(raw_client, email="expiry-member@example.com")
    _apply(raw_client, member)
    denied = await raw_client.patch(path, json={"expires_on": None}, headers=member.headers())
    assert denied.status_code == 403
    _apply(raw_client, operator)
    saved = await raw_client.get(path)
    assert saved.json()["expires_on"] == end
    notices = await raw_client.get("/api/notifications")
    assert notices.status_code == 200, notices.text
    notice = next(
        item
        for item in notices.json()["items"]
        if (item.get("target") or {}).get("id") == response.json()["id"]
    )
    assert notice["payload"]["expires_on"] == end
    assert notice["target"]["name"] == "fixture"
    assert "expiry-fixture" not in notices.text
    csrf_denied = await raw_client.patch(
        path, json={"expires_on": None}, headers={"If-Match": saved.headers["etag"]}
    )
    assert csrf_denied.status_code == 403
    cleared = await raw_client.patch(
        path,
        json={"expires_on": None},
        headers={**operator.headers(), "If-Match": saved.headers["etag"]},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["expires_on"] is None
    assert end not in (await raw_client.get("/api/notifications")).text


@pytest.mark.parametrize("company", [False, True], ids=["personal", "company"])
async def test_credential_end_dates_require_current_rights_and_csrf(
    raw_client: AsyncClient, company: bool
) -> None:
    from app.migrations.org_authz_v1.contracts import TENANT

    owner = await _register(raw_client, email="expiry-owner@example.com", super_first=True)
    member = await _register(raw_client, email="expiry-other@example.com")
    _apply(raw_client, owner)
    base = f"/api/tenants/{TENANT}/credentials" if company else "/api/credentials"
    end = (_fixture_datetime.now(_FIXTURE_UTC).date() + timedelta(days=10)).isoformat()
    payload = {
        "name": "월별 정산",
        "definition_key": "openai",
        "data": {"api_key": "expiry-fixture"},
        "expires_on": end,
    }
    missing = await raw_client.post(base, json=payload)
    assert missing.status_code == 403 and missing.json()["error"]["code"] == "csrf_mismatch"
    created = await raw_client.post(base, json=payload, headers=owner.headers())
    assert created.status_code == 201, created.text
    path = f"{base}/{created.json()['id']}"
    version = {"If-Match": created.headers["etag"]}
    clear = {"expires_on": None}
    missing = await raw_client.patch(path, json=clear, headers=version)
    assert missing.status_code == 403 and missing.json()["error"]["code"] == "csrf_mismatch"

    _apply(raw_client, member)
    denied = await raw_client.patch(path, json=clear, headers={**member.headers(), **version})
    assert denied.status_code == (403 if company else 404), denied.text
    assert end not in denied.text and payload["name"] not in denied.text

    _apply(raw_client, owner)
    current = next(
        row for row in (await raw_client.get(base)).json() if row["id"] == created.json()["id"]
    )
    assert current["expires_on"] == end
    cleared = await raw_client.patch(path, json=clear, headers={**owner.headers(), **version})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["expires_on"] is None
