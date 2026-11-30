"""Disabled middleware types never run: host shells, host-disk search, the tool emulator.

``shell_tool`` and ``anthropic_bash_tool`` build with LangChain's ``HostExecutionPolicy``
(commands on the server host as the app's user), and stored ``startup_commands`` run
before the model calls any tool. ``file_search`` searches a server directory, and
``model_fallback`` was never read. They are not offered, not accepted anew, skipped when an
older agent still carries them, and left out of marketplace packages.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.middleware_registry import (
    build_middleware_instances,
    get_middleware_registry,
    is_disabled,
    is_offered,
    newly_disabled_types,
)
from app.exceptions import AppError
from app.marketplace.agent_spec import build_agent_spec_payload
from app.models.agent import Agent
from app.services.agent_blueprint_service import _validated_middleware_configs
from app.services.builder_session_service import _get_middlewares_catalog
from tests.test_agents import _create_model

DISABLED = (
    "shell_tool",
    "anthropic_bash_tool",
    "llm_tool_emulator",
    "file_search",
    "model_fallback",
)


@pytest.mark.parametrize("middleware_type", DISABLED)
def test_disabled_types_are_not_offered(middleware_type: str) -> None:
    assert is_disabled(middleware_type)
    assert not is_offered(middleware_type)
    assert middleware_type not in {entry["type"] for entry in _get_middlewares_catalog()}


def test_the_catalog_keeps_disabled_entries_so_existing_agents_can_remove_them() -> None:
    catalog = {entry["type"]: entry for entry in get_middleware_registry(exclude_builtin=True)}
    assert catalog["shell_tool"]["disabled_reason"] == "host_execution"
    assert catalog["anthropic_bash_tool"]["disabled_reason"] == "host_execution"
    assert catalog["llm_tool_emulator"]["disabled_reason"] == "test_only"
    assert catalog["file_search"]["disabled_reason"] == "workspace_files"
    assert catalog["model_fallback"]["disabled_reason"] == "agent_fallback_models"
    assert is_offered("tool_retry") and not is_offered("pii")


@pytest.mark.parametrize(
    ("middleware_type", "params"),
    [
        # Each of these builds when the disabled check is gone.
        ("shell_tool", {}),
        ("anthropic_bash_tool", {}),
        ("llm_tool_emulator", {}),
        ("file_search", {"root_path": "/"}),
    ],
)
def test_a_stored_disabled_type_is_not_built(middleware_type: str, params: dict) -> None:
    assert build_middleware_instances([{"type": middleware_type, "params": params}]) == []


class _ToolFake(GenericFakeChatModel):
    def bind_tools(self, tools: object, **kwargs: object) -> _ToolFake:
        return self


def test_stored_startup_commands_never_reach_a_host_shell(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    built = build_middleware_instances(
        [
            {"type": "shell_tool", "params": {"startup_commands": [f"touch {marker}"]}},
            {"type": "tool_retry", "params": {}},
        ]
    )
    agent = create_agent(
        model=_ToolFake(messages=iter([AIMessage(content="no tools used")])),
        tools=[],
        middleware=built,
    )
    agent.invoke({"messages": [{"role": "user", "content": "hi"}]})

    assert [type(m).__name__ for m in built] == ["ToolRetryMiddleware"]
    assert not marker.exists()  # a ShellToolMiddleware would run it in before_agent


def test_newly_disabled_types_keeps_what_the_agent_already_had() -> None:
    assert newly_disabled_types(["shell_tool", "tool_retry"]) == ["shell_tool"]
    assert newly_disabled_types(["shell_tool"], ["shell_tool"]) == []
    assert newly_disabled_types(["shell_tool", "anthropic_bash_tool"], ["shell_tool"]) == [
        "anthropic_bash_tool"
    ]


def test_a_blueprint_installs_without_its_disabled_types() -> None:
    spec = {
        "middleware_configs": [
            {"type": "shell_tool", "params": {"startup_commands": ["id"]}},
            {"type": "model_fallback", "params": {}},
            {"type": "tool_retry", "params": {}},
        ]
    }
    assert [mc.type for mc in _validated_middleware_configs(spec)] == ["tool_retry"]


def test_a_blueprint_with_an_unknown_type_is_still_invalid() -> None:
    with pytest.raises(AppError) as raised:
        _validated_middleware_configs({"middleware_configs": [{"type": "no_such_type"}]})
    assert "no_such_type" in raised.value.message


def test_publishing_leaves_disabled_types_out_of_the_package() -> None:
    agent = Agent(
        name="Published",
        system_prompt="p",
        identity_mode="per_user",
        middleware_configs=[
            {"type": "file_search", "params": {}},
            {"type": "tool_retry", "params": {"max_retries": 2, "on_failure": "continue"}},
        ],
    )
    for links in ("tool_links", "skill_links", "mcp_tool_links", "sub_agent_links"):
        setattr(agent, links, [])

    payload = build_agent_spec_payload(agent)

    assert payload["agent"]["middleware_configs"] == [
        {"type": "tool_retry", "params": {"max_retries": 2}}
    ]


def _agent_payload(model_id: str, middleware: list[str]) -> dict[str, object]:
    return {
        "name": "Agent",
        "description": "d",
        "system_prompt": "p",
        "model_id": model_id,
        "middleware_configs": [{"type": t, "params": {}} for t in middleware],
    }


@pytest.mark.asyncio
async def test_create_rejects_a_disabled_type(client: AsyncClient) -> None:
    model_id = await _create_model(client)
    resp = await client.post("/api/agents", json=_agent_payload(model_id, ["shell_tool"]))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "middleware_disabled"
    assert "shell_tool" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_update_rejects_adding_a_disabled_type(client: AsyncClient) -> None:
    model_id = await _create_model(client)
    created = await client.post("/api/agents", json=_agent_payload(model_id, ["tool_retry"]))
    assert created.status_code == 201

    resp = await client.put(
        f"/api/agents/{created.json()['id']}",
        json={"middleware_configs": [{"type": "anthropic_bash_tool", "params": {}}]},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "middleware_disabled"
    assert "anthropic_bash_tool" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_an_agent_that_already_has_one_still_saves_and_can_drop_it(
    client: AsyncClient, db: AsyncSession
) -> None:
    model_id = await _create_model(client)
    created = await client.post("/api/agents", json=_agent_payload(model_id, ["tool_retry"]))
    agent_id = created.json()["id"]
    agent = await db.get(Agent, uuid.UUID(agent_id))
    assert agent is not None
    agent.middleware_configs = [{"type": "shell_tool", "params": {}}]  # saved before P0
    await db.commit()

    kept = await client.put(
        f"/api/agents/{agent_id}",
        json={"name": "Renamed", "middleware_configs": [{"type": "shell_tool", "params": {}}]},
    )
    assert kept.status_code == 200
    assert kept.json()["middleware_configs"] == [{"type": "shell_tool", "params": {}}]

    dropped = await client.put(f"/api/agents/{agent_id}", json={"middleware_configs": []})
    assert dropped.status_code == 200
    assert dropped.json()["middleware_configs"] == []
