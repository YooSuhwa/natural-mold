"""Tool connection card, step 1-1, external Agent API: a run accepted on ``/v1/runs/wait``
or ``/v1/runs/stream`` whose optional tool has no connection starts without it, and the
run's own start keeps that tool on the run (``metadata_json["connection_skipped"]``).

The HTTP routes build the configuration with the real resolver
(``build_config_for_run``: planner, credential resolver, ``build_tools_config``) and run it
through the owned execution in ``app/agent_api/run_execution.py``; only the model call
(``execute_agent_invoke`` / ``execute_agent_stream``) is stubbed.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import runtime_service
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.models.agent_api import AgentApiRun, AgentDeployment
from app.models.conversation_run import ConversationRun
from app.models.mcp_tool import AgentMcpToolLink
from app.models.tool import AgentToolLink, Tool
from tests.authz.d04_support import add_server, add_tool
from tests.authz.f05_support import bind, per_user_tool
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key

MESSAGES = [{"role": "user", "content": "Hi"}]


async def _seed(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, Tool, Tool]:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)
    # A required tool that needs no connection, and an optional per-user tool the key
    # owner never connected.
    kept = await add_tool(db, owner=TEST_USER_ID)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=kept.id, required=True))
    await db.commit()
    optional = await per_user_tool(db, agent, owner=TEST_USER_ID)
    return deployment.public_id, cleartext, kept, optional


def _tool_ids(cfg: Any) -> set[str]:
    return {str(config.get("tool_id")) for config in cfg.tools_config}


async def _stored_skip(public_run_id: str) -> tuple[ConversationRun, list[dict[str, Any]]]:
    async with TestSession() as fresh:
        api_run = await fresh.scalar(
            select(AgentApiRun).where(AgentApiRun.public_id == public_run_id)
        )
        assert api_run is not None and api_run.conversation_run_id is not None
        stored = await fresh.get(ConversationRun, api_run.conversation_run_id)
    assert stored is not None
    return stored, list((stored.metadata_json or {}).get(requirements.SKIPPED_KEY) or [])


def _assert_only(skipped: list[dict[str, Any]], tool_id: uuid.UUID) -> None:
    assert len(skipped) == 1
    [item] = skipped
    assert (item["reason"], item["required"]) == ("missing", False)
    assert (item["resource"]["type"], item["resource"]["id"]) == ("tool", str(tool_id))


async def test_a_wait_run_starts_without_the_optional_tool_and_records_it(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    public_id, cleartext, kept, optional = await _seed(db, monkeypatch)
    seen: dict[str, Any] = {}

    async def fake_invoke(cfg: Any, _messages: Any, **_kwargs: Any) -> str:
        seen["tools"] = _tool_ids(cfg)
        return "done"

    monkeypatch.setattr(runtime_service, "execute_agent_invoke", fake_invoke)

    response = await client.post(
        "/v1/runs/wait",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": public_id, "input": {"messages": MESSAGES}},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["output"] == {"answer": "done"}
    # The run used the required tool only; the unconnected optional tool was left out.
    assert seen["tools"] == {str(kept.id)}
    stored, skipped = await _stored_skip(body["id"])
    assert stored.status == "completed"
    _assert_only(skipped, optional.id)


async def test_a_stream_run_starts_without_the_optional_tool_and_records_it(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    public_id, cleartext, kept, optional = await _seed(db, monkeypatch)
    seen: dict[str, Any] = {}

    async def fake_stream(cfg: Any, _messages: Any, **_kwargs: Any):
        seen["tools"] = _tool_ids(cfg)
        yield 'event: content_delta\ndata: {"content":"Hi"}\n\n'

    monkeypatch.setattr(runtime_service, "execute_agent_stream", fake_stream)

    async with client.stream(
        "POST",
        "/v1/runs/stream",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": public_id, "input": {"messages": MESSAGES}},
    ) as response:
        text = (await response.aread()).decode()

    assert response.status_code == 200
    assert "event: run_end" in text and "event: error" not in text
    assert seen["tools"] == {str(kept.id)}
    async with TestSession() as fresh:
        public_run_id = await fresh.scalar(select(AgentApiRun.public_id))
    assert public_run_id is not None
    stored, skipped = await _stored_skip(public_run_id)
    assert stored.status == "completed"
    _assert_only(skipped, optional.id)


async def test_a_required_tools_provider_trouble_answers_503_on_the_external_api(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A27, second half: a required MCP whose token refresh meets provider trouble is
    a temporary failure (503 ``CREDENTIAL_TEMPORARILY_UNAVAILABLE``), not a missing one."""
    from tests.authz.test_connection_skip_p3 import _expired_oauth, _provider, _status

    public_id, cleartext, _kept, _optional = await _seed(db, monkeypatch)
    deployment = await db.scalar(
        select(AgentDeployment).where(AgentDeployment.public_id == public_id)
    )
    assert deployment is not None
    server, mcp_tool = await add_server(db, owner=TEST_USER_ID)
    server.credential_mode, server.credential_definition_key = "per_user", "mcp_oauth2"
    db.add(AgentMcpToolLink(agent_id=deployment.agent_id, mcp_tool_id=mcp_tool.id, required=True))
    await db.commit()
    await bind(db, TEST_USER_ID, "mcp_server", server.id, await _expired_oauth(db, TEST_USER_ID))
    calls = _provider(monkeypatch, _status(503))

    async def never(*_a: Any, **_k: Any) -> str:
        raise AssertionError("the run must not start")

    monkeypatch.setattr(runtime_service, "execute_agent_invoke", never)

    response = await client.post(
        "/v1/runs/wait",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": public_id, "input": {"messages": MESSAGES}},
    )

    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == "CREDENTIAL_TEMPORARILY_UNAVAILABLE"
    [item] = error["details"]["connection"]["requirements"]
    assert (item["reason"], item["required"]) == ("transient", True)
    assert item["resource"]["type"] == "mcp_server"
    assert calls == ["refresh-1"]
