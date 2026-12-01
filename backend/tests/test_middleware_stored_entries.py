"""Stored middleware entries the settings screen cannot show, or that never run.

* The builder and the assistant could add a type the settings catalog hides (the runtime
  installs its own ``summarization``), and the builder stored any name its model wrote.
* An unknown stored type failed request validation, so an agent carrying one could not be
  saved at all: the settings screen sends stored entries back.
* An entry that never runs (unknown or disabled type) still kept the run off the lease,
  off background targets and off recovery, and its stored model could stop the run.
* Publishing copied a stored unknown type into the package, and creating an agent from
  the installed package was then refused (``unknown middleware keys``).
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.middleware_registry import (
    MIDDLEWARE_REGISTRY,
    get_middleware_registry,
    is_offered,
    never_runs,
)
from app.agent_runtime.runtime.models import MiddlewareModelCredentialRequiredError
from app.agent_runtime.runtime_component_builder import _resolve_middleware_model_params
from app.marketplace.agent_spec import build_agent_spec_payload
from app.models.agent import Agent
from app.schemas.builder import BuilderStatus
from app.services.agent_blueprint_service import _validated_middleware_configs
from app.services.builder_service import _get_middlewares_catalog, confirm_build, create_session
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_agents import _create_model
from tests.test_builder_service import _seed_model, _seed_user

# What the runtime installs itself (Deep Agents, or Moldy's own todo/filesystem surface).
RUNTIME_INSTALLED = ("summarization", "filesystem", "subagent", "todo_list")


def test_the_offered_set_is_what_the_settings_picker_shows() -> None:
    # The picker lists /api/middlewares minus superseded and disabled entries.
    picker = {
        entry["type"]
        for entry in get_middleware_registry(exclude_builtin=True)
        if not entry.get("superseded_by") and not entry.get("disabled_reason")
    }
    offered = {key for key in MIDDLEWARE_REGISTRY if is_offered(key)}
    assert offered == picker
    assert {entry["type"] for entry in _get_middlewares_catalog()} == offered
    for hidden in (*RUNTIME_INSTALLED, "anthropic_prompt_caching"):
        assert not is_offered(hidden), hidden
    assert is_offered("human_in_the_loop")  # its stored interrupt_on is read at run time


def test_never_runs_is_an_unknown_or_disabled_type() -> None:
    assert never_runs("retired_type") and never_runs("")
    assert never_runs("shell_tool") and never_runs("model_fallback")
    assert not never_runs("tool_retry")
    assert not never_runs("human_in_the_loop")
    assert not never_runs("summarization")


@pytest.mark.asyncio
async def test_builder_finalization_keeps_only_offered_types(db: AsyncSession) -> None:
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()
    session = await create_session(db, unit_context(TEST_USER_ID), "봇")
    session.status = BuilderStatus.CONFIRMING
    session.draft_config = {
        "name": "Bot",
        "system_prompt": "p",
        "tools": [],
        "middlewares": [
            "tool_retry",
            "summarization",  # the runtime installs its own
            "todo_list",
            "made_up_middleware",  # a name the builder model wrote
            "Tool_Retry",
            "shell_tool",  # disabled
            "pii",  # superseded by guardrails
            "human_in_the_loop",
        ],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session, context=unit_context(TEST_USER_ID))

    assert agent is not None
    assert agent.middleware_configs == [
        {"type": "tool_retry", "params": {}},
        {"type": "human_in_the_loop", "params": {}},
    ]


def _payload(model_id: str, configs: list[dict]) -> dict:
    return {
        "name": "A",
        "description": "d",
        "system_prompt": "p",
        "model_id": model_id,
        "middleware_configs": configs,
    }


@pytest.mark.asyncio
async def test_create_refuses_an_unknown_type(client: AsyncClient) -> None:
    model_id = await _create_model(client)
    for params in ({}, {"knob": 1}):
        configs = [{"type": "retired_type", "params": params}]
        resp = await client.post("/api/agents", json=_payload(model_id, configs))
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "middleware_unknown"
        assert "retired_type" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_update_keeps_a_stored_unknown_entry_and_refuses_a_new_one(
    client: AsyncClient, db: AsyncSession
) -> None:
    model_id = await _create_model(client)
    created = await client.post("/api/agents", json=_payload(model_id, []))
    agent_id = created.json()["id"]
    agent = await db.get(Agent, uuid.UUID(agent_id))
    assert agent is not None
    stored = {"type": "retired_type", "params": {"knob": 1}}
    agent.middleware_configs = [stored]  # saved before the type left the catalog
    await db.commit()

    kept = await client.put(
        f"/api/agents/{agent_id}", json={"name": "Renamed", "middleware_configs": [stored]}
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["middleware_configs"] == [stored]

    added = {"type": "invented_type", "params": {}}
    resp = await client.put(f"/api/agents/{agent_id}", json={"middleware_configs": [stored, added]})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "middleware_unknown"
    assert "invented_type" in resp.json()["error"]["message"]
    assert "retired_type" not in resp.json()["error"]["message"]

    dropped = await client.put(f"/api/agents/{agent_id}", json={"middleware_configs": []})
    assert dropped.status_code == 200
    assert dropped.json()["middleware_configs"] == []


def test_publishing_leaves_out_every_type_that_never_runs() -> None:
    agent = Agent(
        name="Published",
        system_prompt="p",
        identity_mode="per_user",
        middleware_configs=[
            {"type": "retired_type", "params": {"knob": 1}},  # left the catalog
            {"type": "tool_retry", "params": {"max_retries": 2}},
            {"type": "Tool_Retry", "params": {}},  # a spelling the builder once stored
            {"type": "shell_tool", "params": {}},  # disabled
        ],
    )
    for links in ("tool_links", "skill_links", "mcp_tool_links", "sub_agent_links"):
        setattr(agent, links, [])

    package = build_agent_spec_payload(agent)["agent"]

    assert package["middleware_configs"] == [{"type": "tool_retry", "params": {"max_retries": 2}}]
    # What creating an agent from the installed package checks: it no longer refuses.
    installed = _validated_middleware_configs(package)
    assert [(entry.type, entry.params) for entry in installed] == [
        ("tool_retry", {"max_retries": 2})
    ]


def test_a_stored_model_on_an_entry_that_never_runs_does_not_stop_the_run() -> None:
    """Readiness calls it skipped; resolving its model needed a key the run does not carry."""
    keys: dict[str, str | None] = {"openai": "sk-agent"}
    for skipped in ("llm_tool_emulator", "retired_type"):
        config = {"type": skipped, "params": {"model": "anthropic:claude-haiku-4-5"}}
        assert _resolve_middleware_model_params([config], keys) == [config]
    running = {"type": "llm_tool_selector", "params": {"model": "anthropic:claude-haiku-4-5"}}
    with pytest.raises(MiddlewareModelCredentialRequiredError):
        _resolve_middleware_model_params([running], keys)
