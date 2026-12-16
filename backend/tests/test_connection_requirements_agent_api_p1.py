"""Tool connection card, step 1-2, external Agent API: a start error's connection
requirements are published for the API key's owner, the way the web chat publishes them
for its viewer (spec 1-2: ``viewer_user_id`` is the caller's user and ``can_view_config``
the readiness answer for the agent).

* the key owner's own missing or temporarily unavailable connection stays theirs
  (``fixable_by="me"``, with the resource id and tool names) on the wait, thread wait,
  compatible and stream routes;
* an item another user must fix keeps its resource id and tool names only for a caller
  who may view the agent's configuration;
* a failure of the accepted run's launch is published the same way.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import runtime_service
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.mcp_tool import AgentMcpToolLink
from app.models.tool import AgentToolLink, Tool
from tests.authz.d04_support import add_server
from tests.authz.f05_support import bind, per_user_tool
from tests.conftest import TEST_USER_ID
from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key

MESSAGES = [{"role": "user", "content": "Hi"}]
ROUTES = ["wait", "thread_wait", "chat_completions", "stream", "chat_completions_stream"]
ANOTHER_USER = uuid.uuid4()


async def _seed(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, Agent]:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)
    return deployment.public_id, cleartext, agent


async def _unbound_required_tool(db: AsyncSession, agent: Agent) -> Tool:
    """A required per-user tool the key owner never bound."""
    tool = await per_user_tool(db, agent, owner=TEST_USER_ID)
    await db.execute(
        update(AgentToolLink).where(AgentToolLink.tool_id == tool.id).values(required=True)
    )
    await db.commit()
    return tool


def _never(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the run must not start")

    monkeypatch.setattr(runtime_service, "execute_agent_invoke", never)
    monkeypatch.setattr(runtime_service, "execute_agent_stream", never)


async def _call(client: AsyncClient, cleartext: str, public_id: str, route: str) -> Response:
    headers = {"Authorization": f"Bearer {cleartext}"}
    run = {"agent_id": public_id, "input": {"messages": MESSAGES}}
    if route == "thread_wait":
        created = await client.post("/v1/threads", headers=headers, json={"agent_id": public_id})
        assert created.status_code == 201, created.text
        thread_id = created.json()["id"]
        return await client.post(f"/v1/threads/{thread_id}/runs/wait", headers=headers, json=run)
    if route.startswith("chat_completions"):
        body = {"model": public_id, "messages": MESSAGES, "stream": route.endswith("stream")}
        return await client.post("/v1/chat/completions", headers=headers, json=body)
    path = "/v1/runs/stream" if route == "stream" else "/v1/runs/wait"
    return await client.post(path, headers=headers, json=run)


def _requirements(response: Response) -> list[dict[str, Any]]:
    return response.json()["error"]["details"]["connection"]["requirements"]


@pytest.mark.parametrize("route", ROUTES)
async def test_the_key_owner_sees_their_own_missing_connection_as_theirs(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    public_id, cleartext, agent = await _seed(db, monkeypatch)
    tool = await _unbound_required_tool(db, agent)
    _never(monkeypatch)

    response = await _call(client, cleartext, public_id, route)

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "credential_binding_required"
    [item] = _requirements(response)
    assert (item["reason"], item["fixable_by"], item["required"]) == ("missing", "me", True)
    assert item["connect"]["kind"] == "binding"
    assert item["resource"] == {"type": "tool", "id": str(tool.id), "name": tool.name}
    assert item["tool_names"] == [tool.name]
    assert "subject_user_id" not in item


async def test_a_provider_outage_on_the_key_owners_connection_stays_theirs(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 503 ``CREDENTIAL_TEMPORARILY_UNAVAILABLE`` for the key owner's own MCP sign-in:
    the item is theirs and keeps its resource id."""
    from tests.authz.test_connection_skip_p3 import _expired_oauth, _provider, _status

    public_id, cleartext, agent = await _seed(db, monkeypatch)
    server, mcp_tool = await add_server(db, owner=TEST_USER_ID)
    server.credential_mode, server.credential_definition_key = "per_user", "mcp_oauth2"
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id, required=True))
    await db.commit()
    await bind(db, TEST_USER_ID, "mcp_server", server.id, await _expired_oauth(db, TEST_USER_ID))
    _provider(monkeypatch, _status(503))
    _never(monkeypatch)

    response = await _call(client, cleartext, public_id, "wait")

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "CREDENTIAL_TEMPORARILY_UNAVAILABLE"
    [item] = _requirements(response)
    assert (item["reason"], item["fixable_by"]) == ("transient", "me")
    assert item["resource"]["id"] == str(server.id)


def _another_users_item() -> dict[str, Any]:
    return requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=uuid.uuid4(),
        resource_name="Docs",
        subject_user_id=ANOTHER_USER,
        requester_user_id=TEST_USER_ID,
        connect_kind="oauth",
        tool_names=["docs_search"],
        credential_id=uuid.uuid4(),
        definition_key="mcp_oauth2",
    )


@pytest.mark.parametrize("route", ["wait", "stream"])
@pytest.mark.parametrize("viewable", [True, False])
async def test_an_owner_item_keeps_its_id_only_for_a_caller_who_may_view_the_config(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    viewable: bool,
) -> None:
    """The key owner may view their own agent's configuration (readiness's answer), so an
    item another user must fix keeps its resource id and tool names; without that access
    it carries the name and reason only."""
    from app.services import readiness_service

    public_id, cleartext, agent = await _seed(db, monkeypatch)
    server, mcp_tool = await add_server(db, owner=TEST_USER_ID)
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    await db.commit()
    item = _another_users_item()
    item["resource"]["id"] = str(server.id)

    async def refused(*_a: Any, **_k: Any) -> Any:
        raise run_resolution.subject_mismatch(reason="shared_unusable", connection=item)

    monkeypatch.setattr(runtime_service, "build_config_for_run", refused)
    if not viewable:

        async def config_viewable(*_: object) -> frozenset[uuid.UUID]:
            return frozenset()

        monkeypatch.setattr(readiness_service, "config_viewable", config_viewable)
    _never(monkeypatch)

    response = await _call(client, cleartext, public_id, route)

    assert response.status_code == 422, response.text
    [public] = _requirements(response)
    assert (public["reason"], public["fixable_by"]) == ("owner_repair", "owner")
    assert public["connect"]["credential_id"] is None
    assert ("id" in public["resource"]) is viewable
    assert public["tool_names"] == (["docs_search"] if viewable else [])
    assert "subject_user_id" not in public


async def test_a_launch_failure_on_the_key_owners_connection_stays_theirs(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's launch (after the start was accepted) needs the key owner's own skill key:
    the answer shows the item as theirs, with its resource id."""
    public_id, cleartext, _agent = await _seed(db, monkeypatch)
    skill_id = uuid.uuid4()

    async def needs_a_key(*_a: Any, **_k: Any) -> Any:
        error = AppError("MARKETPLACE_CREDENTIAL_REQUIRED", "missing skill key", 422)
        item = requirements.requirement(
            reason="missing",
            resource_type="skill",
            resource_id=skill_id,
            resource_name="Report",
            subject_user_id=TEST_USER_ID,
            requester_user_id=TEST_USER_ID,
            connect_kind="api_key",
            phase="launch",
        )
        raise requirements.attach(error, [item])

    monkeypatch.setattr(runtime_service, "execute_owned_wait", needs_a_key)

    response = await _call(client, cleartext, public_id, "wait")

    assert response.status_code == 422, response.text
    [item] = _requirements(response)
    assert (item["reason"], item["fixable_by"], item["phase"]) == ("missing", "me", "launch")
    assert item["resource"] == {"type": "skill", "id": str(skill_id), "name": "Report"}
