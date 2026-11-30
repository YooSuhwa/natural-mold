"""Middleware models run on the agent's own model route; moderation clients are kept.

* A run carries only its agent's provider key, and that key belongs to the agent's model
  route (provider and base URL). A middleware ``provider:model`` was built without the
  base URL, so a gateway's key went to the provider's default endpoint.
* ``openai_moderation`` built an OpenAI client pair on fresh httpx clients for every run
  and never closed them (httpx does not close a pool when it is collected). The pair is
  now kept per key and route like a cached chat model: bounded, closed on eviction and by
  ``clear_model_cache``.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import model_client_cache
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.identity import (
    AGENT_IDENTITY_FIXED,
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.model_client_cache import clear_model_cache
from app.agent_runtime.runtime.models import (
    MiddlewareModelCredentialRequiredError,
    _with_moderation_clients,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.runtime_access_planner import RuntimeAccessPlan, RuntimeAccessPlanner
from app.credentials.run_subject import subject_for_agent
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.model import Model
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID
from tests.feature_setting_helpers import enable_child_instructions

MODERATION = [{"type": "openai_moderation", "params": {}}]


@pytest.fixture(autouse=True)
def _fresh_client_caches() -> Iterator[None]:
    clear_model_cache()
    yield
    clear_model_cache()


class _Stop(Exception):
    """Ends preparation right after the configured middleware was resolved."""


def _selector(model: str) -> dict[str, Any]:
    return {"type": "llm_tool_selector", "params": {"model": model}}


def _cfg(
    *,
    provider: str = "openai",
    base_url: str | None = None,
    key: str = "sk-agent-route",
    middleware: list[dict[str, Any]] | None = None,
) -> AgentConfig:
    # Every run entry builds ``provider_api_keys`` from the agent's own model and key.
    return AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider=provider,
        model_name="agent-model",
        api_key=key,
        base_url=base_url,
        system_prompt="",
        tools_config=[],
        thread_id="middleware-route-thread",
        middleware_configs=middleware,
        provider_api_keys={provider: key},
    )


def _stop_at_middleware_build(monkeypatch: pytest.MonkeyPatch) -> list[list[dict[str, Any]]]:
    """Run the real preparation up to the middleware build and keep what it was given."""
    captured: list[list[dict[str, Any]]] = []

    def capture(configs: list[dict[str, Any]]) -> list[Any]:
        captured.append(configs)
        raise _Stop

    async def memory_off(_cfg: AgentConfig, *, is_trigger_mode: bool) -> str:
        return "off"

    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [object()])
    monkeypatch.setattr(builder, "build_skill_dependency_tool_configs", lambda **_kw: [])
    monkeypatch.setattr(builder, "_memory_write_policy_for_run", memory_off)
    monkeypatch.setattr(builder, "build_middleware_instances", capture)
    return captured


async def _prepare(cfg: AgentConfig) -> None:
    with pytest.raises(_Stop):
        await builder._prepare_runtime_components(
            cfg,
            is_trigger_mode=False,
            include_ask_user=False,
            include_agent_memory_file=False,
        )


def _wire(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every provider SDK's async transport answers 401 here, keeping each request.

    The OpenAI family sends through ``httpx``; the Anthropic SDK through ``httpx2``.
    """
    seen: list[Any] = []
    for http in (httpx, httpx2):

        async def answer(_transport: Any, request: Any, http: Any = http) -> Any:
            seen.append(request)
            return http.Response(401, json={"error": {"message": "stop"}}, request=request)

        monkeypatch.setattr(http.AsyncHTTPTransport, "handle_async_request", answer)
    return seen


async def _sent(model: Any, seen: list[Any]) -> tuple[str, str]:
    """Where one call of ``model`` went, and the key it carried."""
    with contextlib.suppress(Exception):  # the wire refuses every call
        await model.ainvoke("which tools?")
    [request] = seen
    key = request.headers.get("x-api-key") or request.headers["authorization"].removeprefix(
        "Bearer "
    )
    return str(request.url), key


@pytest.mark.parametrize(
    ("provider", "base_url", "endpoint"),
    [
        ("openai", None, "https://api.openai.com/v1/chat/completions"),
        (
            "openai",
            "https://openai-proxy.example/v1",
            "https://openai-proxy.example/v1/chat/completions",
        ),
        (
            "openai_compatible",
            "https://team-gateway.example/v1",
            "https://team-gateway.example/v1/chat/completions",
        ),
        (
            "custom",
            "https://custom-gateway.example/v1",
            "https://custom-gateway.example/v1/chat/completions",
        ),
        (
            "anthropic",
            "https://anthropic-gateway.example",
            "https://anthropic-gateway.example/v1/messages",
        ),
    ],
)
async def test_a_middleware_model_on_the_agent_provider_runs_on_the_agent_route(
    monkeypatch: pytest.MonkeyPatch, provider: str, base_url: str | None, endpoint: str
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://env-route.invalid/v1")
    captured = _stop_at_middleware_build(monkeypatch)
    seen = _wire(monkeypatch)

    await _prepare(
        _cfg(provider=provider, base_url=base_url, middleware=[_selector(f"{provider}:pick")])
    )

    [[config]] = captured
    assert await _sent(config["params"]["model"], seen) == (endpoint, "sk-agent-route")


async def test_a_middleware_model_on_another_provider_still_needs_its_own_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stop_at_middleware_build(monkeypatch)
    factory = MagicMock(side_effect=AssertionError("built a model for another provider"))
    monkeypatch.setattr(builder, "create_chat_model", factory)
    cfg = _cfg(
        provider="openai_compatible",
        base_url="https://team-gateway.example/v1",
        middleware=[_selector("openai:gpt-5.4-mini")],
    )

    with pytest.raises(MiddlewareModelCredentialRequiredError) as raised:
        await builder._prepare_runtime_components(
            cfg,
            is_trigger_mode=False,
            include_ask_user=False,
            include_agent_memory_file=False,
        )

    assert raised.value.code == "middleware_model_credential_required"
    factory.assert_not_called()


def _agent(*, user_id: uuid.UUID, name: str, model: Model) -> Agent:
    agent_id = uuid.uuid4()
    agent = Agent(
        id=agent_id,
        user_id=user_id,
        name=name,
        description=f"{name} role",
        system_prompt=f"{name} prompt",
        model_id=model.id,
        model=model,
        runtime_name=make_agent_runtime_name(agent_id),
        identity_mode=AGENT_IDENTITY_FIXED,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    agent.tool_links = []
    agent.mcp_tool_links = []
    agent.skill_links = []
    agent.sub_agent_links = []
    return agent


async def test_a_child_agent_middleware_model_runs_on_the_child_route(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.subagents import build_subagents_config

    enable_child_instructions(monkeypatch, False)
    owner_id = uuid.uuid4()
    await ensure_unit_scope(
        db,
        CurrentUser(
            id=owner_id, email=f"{owner_id}@example.com", name="Route owner", is_super_user=False
        ),
    )
    parent_model = Model(
        id=uuid.uuid4(),
        provider="openai",
        model_name="gpt-5.4",
        display_name="Parent model",
        base_url="https://parent-proxy.example/v1",
    )
    child_model = Model(
        id=uuid.uuid4(),
        provider="openai_compatible",
        model_name="team-model",
        display_name="Child model",
        base_url="https://child-gateway.example/v1",
    )
    parent = _agent(user_id=owner_id, name="Parent", model=parent_model)
    child = _agent(user_id=owner_id, name="Child", model=child_model)
    child.middleware_configs = [_selector("openai_compatible:pick")]
    parent.sub_agent_links = [
        AgentSubAgentLink(
            parent_agent_id=parent.id, sub_agent_id=child.id, sub_agent=child, position=0
        )
    ]
    db.add_all([parent_model, child_model, parent, child])
    await db.commit()
    identity = resolve_agent_run_identity(
        agent_id=parent.id,
        agent_owner_user_id=parent.user_id,
        runtime_name=parent.runtime_name,
        identity_mode=parent.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=owner_id,
    )
    parent_cfg = AgentConfig(
        org_context=unit_context(owner_id),
        provider="openai",
        model_name="gpt-5.4",
        api_key="parent-key",
        base_url="https://parent-proxy.example/v1",
        system_prompt=parent.system_prompt,
        tools_config=[],
        thread_id=str(uuid.uuid4()),
        agent_id=str(parent.id),
        agent_name=parent.name,
        user_id=str(parent.user_id),
        provider_api_keys={"openai": "parent-key"},
        agent_owner_user_id=str(parent.user_id),
        caller_user_id=str(owner_id),
        credential_subject_user_id=str(identity.credential_subject_user_id),
        identity_mode=identity.identity_mode,
        agent_runtime_name=identity.runtime_name,
    )

    async def no_tools(_agent: Agent, **_kwargs: object) -> list[dict[str, object]]:
        return []

    async def no_links(planner: RuntimeAccessPlanner, agent: Agent, **_: object):
        subject = subject_for_agent(agent, planner.context, planner.identity)
        return RuntimeAccessPlan(agent, subject, (), (), (), ())

    monkeypatch.setattr(
        "app.agent_runtime.subagents.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="child-key"),
    )
    monkeypatch.setattr("app.agent_runtime.subagents.chat_service.build_tools_config", no_tools)
    monkeypatch.setattr(
        "app.agent_runtime.subagents.chat_service.build_agent_skills", lambda *_a, **_kw: []
    )
    monkeypatch.setattr(RuntimeAccessPlanner, "plan", no_links)
    captured = _stop_at_middleware_build(monkeypatch)
    seen = _wire(monkeypatch)

    with pytest.raises(_Stop):
        await build_subagents_config(parent, db=db, parent_cfg=parent_cfg, is_trigger_mode=False)

    [[config]] = captured
    assert await _sent(config["params"]["model"], seen) == (
        "https://child-gateway.example/v1/chat/completions",
        "child-key",
    )


def _moderation(cfg: AgentConfig) -> tuple[Any, Any]:
    [config] = _with_moderation_clients(MODERATION, cfg)
    return config["params"]["client"], config["params"]["async_client"]


async def test_two_runs_on_one_route_share_the_moderation_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _stop_at_middleware_build(monkeypatch)
    route = "https://openai-proxy.example/v1"

    await _prepare(_cfg(base_url=route, middleware=MODERATION))
    await _prepare(_cfg(base_url=route, middleware=MODERATION))

    first, second = ([config["params"] for config in configs] for configs in captured)
    assert first[0]["client"] is second[0]["client"]
    assert first[0]["async_client"] is second[0]["async_client"]
    for client in (first[0]["client"], first[0]["async_client"]):
        assert (str(client.base_url), client.api_key) == (f"{route}/", "sk-agent-route")
        assert not client.is_closed()


@pytest.mark.parametrize(
    ("key", "base_url", "endpoint"),
    [
        ("sk-other-key", None, "https://api.openai.com/v1/"),
        ("sk-agent-route", "https://other-proxy.example/v1", "https://other-proxy.example/v1/"),
    ],
)
def test_another_key_or_route_gets_its_own_moderation_clients(
    key: str, base_url: str | None, endpoint: str
) -> None:
    first = _moderation(_cfg())
    second = _moderation(_cfg(key=key, base_url=base_url))

    assert first[0] is not second[0]
    assert first[1] is not second[1]
    for client in second:
        assert (str(client.base_url), client.api_key) == (endpoint, key)


def test_an_evicted_moderation_pair_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Moderation clients share the chat model cache's bound.
    monkeypatch.setattr(model_client_cache, "_MODEL_CACHE_MAXSIZE", 1)

    oldest = _moderation(_cfg(key="sk-oldest"))
    newest = _moderation(_cfg(key="sk-newest"))

    assert [client.is_closed() for client in oldest] == [True, True]
    assert [client.is_closed() for client in newest] == [False, False]
    assert _moderation(_cfg(key="sk-newest"))[1] is newest[1]


def test_clear_model_cache_closes_the_moderation_clients() -> None:
    kept = _moderation(_cfg())

    clear_model_cache()

    assert [client.is_closed() for client in kept] == [True, True]
    assert _moderation(_cfg())[1] is not kept[1]


def test_the_moderation_cache_is_not_keyed_by_the_key() -> None:
    _moderation(_cfg(key="sk-never-a-cache-key"))

    assert "sk-never-a-cache-key" not in repr(list(model_client_cache._MODERATION_CLIENTS))
