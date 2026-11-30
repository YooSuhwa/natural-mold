"""Stored middleware params: ``config_schema`` is the whole contract.

Before, any stored key went straight to the constructor, and one bad key made the whole
middleware vanish from the run with only a log line (a lost call limit, a lost retry), a
stored ``retry_on`` replaced Moldy's refusal-aware callables, and a bare ``model`` name
built a model from the process environment key.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.middleware_registry import (
    build_middleware_instances,
    middleware_param_errors,
    portable_middleware_configs,
    run_blocker,
)
from app.models.agent import Agent
from app.services.agent_blueprint_service import _validated_middleware_configs
from tests.test_agents import _create_model


@pytest.mark.parametrize(
    ("middleware_type", "params", "bad"),
    [
        ("tool_call_limit", {"run_limit": -1}, "run_limit"),
        ("tool_call_limit", {"on_failure": "x"}, "on_failure"),
        ("tool_call_limit", {"exit_behavior": "explode"}, "exit_behavior"),
        ("model_retry", {"max_retries": 99}, "max_retries"),
        ("model_retry", {"retry_on": "x"}, "retry_on"),
        ("model_call_limit", {"run_limit": True}, "run_limit"),
        ("llm_tool_selector", {"model": "gpt-4o"}, "model"),
        ("llm_tool_selector", {"always_include": ["ok", 3]}, "always_include"),
        ("openai_moderation", {"model": "openai:omni-moderation-latest"}, "model"),
        ("openai_moderation", {"client": {}}, "client"),
        ("pii", {"detector": "(a+)+$"}, "detector"),  # honoured only as stored before
        ("pii", {"pii_type": "api_key"}, "pii_type"),
        (
            "openai_moderation",
            {"violation_message": "{categories:>2000000000}"},
            "violation_message",
        ),
        ("openai_moderation", {"violation_message": "{0.__class__}"}, "violation_message"),
        ("tool_call_limit", {"run_limit": 50, "thread_limit": 10}, "run_limit"),
        ("summarization", {"trigger": [["tokens"], 5]}, "trigger"),
        (
            "human_in_the_loop",
            {"interrupt_on": {"send": {"allowed_decisions": ["x"]}}},
            "interrupt_on",
        ),
        ("human_in_the_loop", {"interrupt_on": {"send": {"when": "always"}}}, "interrupt_on"),
        ("context_editing", {"edits": [{}]}, "edits"),
    ],
)
def test_undeclared_or_out_of_range_params_are_named(
    middleware_type: str, params: dict, bad: str
) -> None:
    assert set(middleware_param_errors(middleware_type, params)) == {bad}


@pytest.mark.parametrize(
    ("middleware_type", "params"),
    [
        ("tool_call_limit", {"limit": 3}),  # stored before run_limit
        ("tool_call_limit", {"run_limit": 5, "thread_limit": 50, "tool_name": "search"}),
        ("llm_tool_selector", {"model": "openai:gpt-5.4-mini", "max_tools": 3}),
        ("openai_moderation", {"model": "omni-moderation-latest", "check_tool_results": True}),
        ("human_in_the_loop", {"interrupt_on": {"send": True, "x": {"allowed_decisions": []}}}),
        ("summarization", {"trigger": ["tokens", 4000]}),
        ("tool_retry", {"tools": ["web_search"], "backoff_factor": 2.0, "jitter": False}),
        ("model_retry", {"initial_delay": 0.5, "max_delay": 30}),
        ("pii", {"pii_type": "email", "apply_to_output": True, "apply_to_tool_results": True}),
        ("tool_call_limit", {"tool_name": "send_email", "run_limit": 0}),
        ("llm_tool_selector", {"on_parsing_failure": ["web_search"], "max_retries": 2}),
        ("openai_moderation", {"violation_message": "Blocked: {categories}"}),
        ("context_editing", {"token_count_method": "model"}),
    ],
)
def test_declared_params_pass(middleware_type: str, params: dict) -> None:
    assert middleware_param_errors(middleware_type, params) == {}


def test_nested_unhashable_values_are_named_not_raised() -> None:
    params = {"interrupt_on": {"send": {"allowed_decisions": [{"x": 1}]}}}
    assert set(middleware_param_errors("human_in_the_loop", params)) == {"interrupt_on"}


@pytest.mark.parametrize(
    ("config", "attribute", "expected"),
    [
        # Constructor kwargs honoured before the schema keep their effect at run time.
        (
            {"type": "tool_retry", "params": {"tools": ["web_search"]}},
            "_tool_filter",
            ["web_search"],
        ),
        (
            {"type": "pii", "params": {"pii_type": "email", "apply_to_tool_results": True}},
            "apply_to_tool_results",
            True,
        ),
        ({"type": "tool_call_limit", "params": {"run_limit": 0}}, "run_limit", 0),
        (
            {
                "type": "pii",
                "params": {
                    "pii_type": "api_key",
                    "detector": "sk-[A-Za-z0-9]{8,}",
                    "strategy": "block",
                },
            },
            "pii_type",
            "api_key",
        ),
    ],
)
def test_stored_restrictions_keep_their_effect(
    config: dict, attribute: str, expected: object
) -> None:
    [middleware] = build_middleware_instances([config])
    assert getattr(middleware, attribute) == expected


def test_a_run_limit_above_the_thread_limit_keeps_the_thread_limit() -> None:
    [limit] = build_middleware_instances(
        [{"type": "tool_call_limit", "params": {"run_limit": 50, "thread_limit": 10}}]
    )
    assert (limit.run_limit, limit.thread_limit) == (None, 10)


def test_a_bad_stored_key_no_longer_drops_the_middleware() -> None:
    [limit] = build_middleware_instances(
        [{"type": "model_call_limit", "params": {"run_limit": "abc", "thread_limit": 7}}]
    )
    assert (limit.run_limit, limit.thread_limit) == (5, 7)


def test_stored_retry_callables_cannot_replace_moldys() -> None:
    [retry] = build_middleware_instances(
        [{"type": "model_retry", "params": {"retry_on": "everything", "on_failure": "x"}}]
    )
    assert retry.retry_on.__name__ == "_retry_unless_refused"
    assert retry.on_failure.__name__ == "_on_failure_reraise_refusal"


def test_a_bare_model_name_never_reaches_the_environment_key() -> None:
    [bare] = build_middleware_instances(
        [{"type": "llm_tool_selector", "params": {"model": "gpt-4o"}}]
    )
    assert bare.model is None  # the agent's own model selects

    resolved = GenericFakeChatModel(messages=iter([]))
    [kept] = build_middleware_instances(
        [{"type": "llm_tool_selector", "params": {"model": resolved}}]
    )
    assert kept.model is resolved


def test_packages_keep_only_valid_params() -> None:
    configs = [
        {"type": "tool_retry", "params": {"max_retries": 2, "on_failure": "x"}},
        {"type": "shell_tool", "params": {}},
    ]
    assert portable_middleware_configs(configs) == [
        {"type": "tool_retry", "params": {"max_retries": 2}}
    ]
    spec = {"middleware_configs": [{"type": "model_retry", "params": {"retry_on": "x"}}]}
    [installed] = _validated_middleware_configs(spec)
    assert installed.params == {}


def test_run_blocker_names_what_does_not_run() -> None:
    selector_on = {"model": "anthropic:claude-haiku-4-5"}
    assert run_blocker("llm_tool_selector", "openai", selector_on) == "fails"
    assert run_blocker("llm_tool_selector", "anthropic", selector_on) is None
    assert run_blocker("shell_tool", "openai") == "skipped"
    assert run_blocker("no_such_type", "openai") == "skipped"
    assert run_blocker("openai_moderation", "anthropic") == "fails"
    assert run_blocker("openai_moderation", "openai") is None
    assert run_blocker("tool_retry", "anthropic") is None


def _payload(model_id: str, configs: list[dict]) -> dict:
    return {
        "name": "A",
        "description": "d",
        "system_prompt": "p",
        "model_id": model_id,
        "middleware_configs": configs,
    }


@pytest.mark.asyncio
async def test_create_rejects_invalid_params(client: AsyncClient) -> None:
    model_id = await _create_model(client)
    configs = [{"type": "tool_call_limit", "params": {"run_limit": -1}}]
    resp = await client.post("/api/agents", json=_payload(model_id, configs))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "middleware_params_invalid"
    assert "tool_call_limit.run_limit" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_update_keeps_an_unchanged_stored_entry_and_rejects_a_changed_one(
    client: AsyncClient, db: AsyncSession
) -> None:
    model_id = await _create_model(client)
    created = await client.post("/api/agents", json=_payload(model_id, []))
    agent_id = created.json()["id"]
    agent = await db.get(Agent, uuid.UUID(agent_id))
    assert agent is not None
    legacy = {"type": "tool_retry", "params": {"max_retries": 3, "old_knob": True}}
    agent.middleware_configs = [legacy]  # saved before the schema existed
    await db.commit()

    kept = await client.put(f"/api/agents/{agent_id}", json={"middleware_configs": [legacy]})
    assert kept.status_code == 200
    assert kept.json()["middleware_configs"] == [legacy]

    changed = {"type": "tool_retry", "params": {"max_retries": 4, "old_knob": True}}
    resp = await client.put(f"/api/agents/{agent_id}", json={"middleware_configs": [changed]})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "middleware_params_invalid"
    assert "tool_retry.old_knob" in resp.json()["error"]["message"]


@pytest.mark.asyncio
async def test_an_unchanged_entry_survives_the_browser_number_round_trip(
    client: AsyncClient, db: AsyncSession
) -> None:
    """JSON.parse turns a stored 2.0 into 2: the entry is still the one that was stored."""
    model_id = await _create_model(client)
    created = await client.post("/api/agents", json=_payload(model_id, []))
    agent_id = created.json()["id"]
    agent = await db.get(Agent, uuid.UUID(agent_id))
    assert agent is not None
    agent.middleware_configs = [{"type": "model_retry", "params": {"old_knob": 2.0}}]
    await db.commit()

    sent_back = [{"type": "model_retry", "params": {"old_knob": 2}}]
    resp = await client.put(
        f"/api/agents/{agent_id}", json={"name": "Renamed", "middleware_configs": sent_back}
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_a_malformed_nested_value_is_a_422_not_a_500(client: AsyncClient) -> None:
    model_id = await _create_model(client)
    configs = [
        {
            "type": "human_in_the_loop",
            "params": {"interrupt_on": {"send": {"allowed_decisions": [{"x": 1}]}}},
        }
    ]
    resp = await client.post("/api/agents", json=_payload(model_id, configs))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "middleware_params_invalid"
