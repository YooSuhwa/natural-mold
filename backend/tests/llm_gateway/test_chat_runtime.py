from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain.agents import create_agent
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.runtime.direct_stream_retry import DirectStreamRetryMiddleware
from app.agent_runtime.runtime.model_refusal import RefusalRetry
from app.agent_runtime.runtime.models import _build_model_candidates
from app.agent_runtime.runtime_agent_preparation import _prepare_runtime_components
from app.agent_runtime.runtime_config import AgentConfig, RuntimeComponents
from app.agent_runtime.stream_retry_authority import StreamAttemptDenied, bind_stream_attempt_check
from app.config import settings
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.lifetime import model_lifetime
from app.llm_gateway.middleware import RouteFallbackMiddleware
from tests.agent_runtime.test_direct_stream_retry import _config
from tests.agent_runtime.test_direct_stream_retry import gateway as gateway
from tests.llm_gateway.fakes import Provider, no_wait

pytestmark = pytest.mark.usefixtures("unconfigured_company")


async def components(cfg: AgentConfig, *, run_id: UUID | None = None) -> RuntimeComponents:
    return await _prepare_runtime_components(
        cfg,
        is_trigger_mode=cfg.run_path == "trigger",
        include_ask_user=False,
        include_agent_memory_file=False,
        run_id=str(run_id) if run_id else None,
    )


async def refusal_policy(_cfg: AgentConfig) -> RefusalRetry:
    return RefusalRetry()


def skip_backoff(runtime: RuntimeComponents) -> None:
    candidate: Any
    for candidate in runtime.model_candidates:
        guard = getattr(candidate, "_lease_guard", None)
        assert isinstance(guard, GatewayGuard)
        candidate._lease_guard = replace(guard, sleep=no_wait)


def graph(runtime: RuntimeComponents, *, checkpointer: Any = None) -> Any:
    return create_agent(
        model=runtime.model,
        middleware=runtime.middleware,
        checkpointer=checkpointer or InMemorySaver(),
    )


async def invoke(runtime: RuntimeComponents) -> str:
    result = await graph(runtime).ainvoke(
        {"messages": [("user", "인사해 주세요.")]},
        {"configurable": {"thread_id": "test"}},
        durability="sync",
    )
    return result["messages"][-1].text


@pytest.mark.usefixtures("gateway")
@pytest.mark.parametrize("path", ["chat", "trigger", "api"])
@pytest.mark.parametrize(("retries", "allowed"), [(None, 3), (0, 1), (1, 2), (9, 3)])
async def test_agent_retry_setting_limits_the_gateway_only(
    monkeypatch: pytest.MonkeyPatch, path: str, retries: int | None, allowed: int
) -> None:
    import openai

    wire = Provider(503).install(monkeypatch)
    cfg = replace(_config(explicit_retries=retries), run_path=path, model_fallback_chain=None)
    async with model_lifetime():
        runtime = await components(cfg)
        assert any(isinstance(item, RouteFallbackMiddleware) for item in runtime.middleware)
        skip_backoff(runtime)
        with pytest.raises(openai.InternalServerError):
            await invoke(runtime)
    assert wire.hosts == ["gateway.test"] * allowed


@pytest.mark.usefixtures("gateway")
@pytest.mark.parametrize("path", ["chat", "trigger", "api"])
async def test_route_switch_shares_the_send_limit_and_preserves_each_key(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    import openai

    monkeypatch.setattr("app.agent_runtime.runtime_preparation.load_refusal_retry", refusal_policy)
    wire = Provider(503).install(monkeypatch)
    cfg = replace(_config(), run_path=path)
    async with model_lifetime():
        runtime = await components(cfg)
        skip_backoff(runtime)
        with pytest.raises(openai.InternalServerError):
            await invoke(runtime)
    assert wire.hosts == ["gateway.test"] * 3 + ["fallback.test"] * 2
    for host, _, headers in wire.sent:
        key = "test-key" if host == "gateway.test" else "test-fallback-only"
        assert headers["authorization"] == f"Bearer {key}"


@pytest.mark.usefixtures("gateway")
async def test_authority_is_checked_again_before_each_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agent_runtime.runtime_preparation.load_refusal_retry", refusal_policy)
    wire = Provider(503).install(monkeypatch)

    async def permit(prepared: bool) -> None:
        assert not prepared
        if wire.sent:
            raise StreamAttemptDenied()

    async with model_lifetime():
        runtime = await components(_config())
        skip_backoff(runtime)
        with bind_stream_attempt_check(permit), pytest.raises(StreamAttemptDenied):
            await invoke(runtime)
    assert wire.hosts == ["gateway.test"]


@pytest.mark.usefixtures("gateway")
@pytest.mark.parametrize("path", ["chat", "trigger", "api"])
async def test_empty_switch_keeps_the_previous_chat_path(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from app.agent_runtime.runtime.studio_retry import StudioAwareRetry

    monkeypatch.setattr(settings, "llm_gateway_callers", "")
    async with model_lifetime():
        runtime = await components(replace(_config(), run_path=path, model_fallback_chain=None))
        expected = DirectStreamRetryMiddleware if path == "chat" else StudioAwareRetry
        assert any(isinstance(item, expected) for item in runtime.middleware)
        assert not any(isinstance(item, RouteFallbackMiddleware) for item in runtime.middleware)
        assert not isinstance(getattr(runtime.model, "_lease_guard", None), GatewayGuard)


@pytest.mark.usefixtures("gateway")
async def test_model_catalog_and_payer_follow_the_actual_selected_route() -> None:
    cfg = _config()
    agent, root, model, key, other, backup_key = (uuid4() for _ in range(6))
    cfg.agent_id = str(agent)
    cfg.user_id = str(cfg.org_context.user_id)
    cfg.usage_root_agent_id = str(root)
    cfg.model_id = str(model)
    cfg.resolved_model_credential_id = str(key)
    cfg.model_catalog = {"cost_per_input_token": "0.00000097", "context_window": 8192}
    assert cfg.model_fallback_chain
    cfg.model_fallback_chain[0].update(
        model_id=str(other),
        resolved_credential_id=str(backup_key),
        catalog={
            "cost_per_output_token": "0.00000061",
            "supports_vision": False,
            "supports_function_calling": False,
            "context_window": 2048,
        },
    )
    async with model_lifetime():
        primary, backup = _build_model_candidates(cfg)
        first = getattr(primary, "_lease_guard", None)
        second = getattr(backup, "_lease_guard", None)
        assert isinstance(first, GatewayGuard)
        assert isinstance(second, GatewayGuard)
        assert first.spec.agent_id == second.spec.agent_id == root
        assert first.spec.user_id == cfg.org_context.user_id
        assert first.spec.org_id == cfg.org_context.org_id
        assert first.spec.tenant_id == cfg.org_context.tenant_id
        assert (first.route.model_id, first.route.credential_id) == (model, key)
        assert (second.route.model_id, second.route.credential_id) == (other, backup_key)
        assert first.route.input_price == Decimal("0.00000097")
        assert second.route.output_price == Decimal("0.00000061")
        assert backup.profile and backup.profile.get("max_input_tokens") == 2048
        assert backup.profile.get("image_inputs") is False
        assert backup.profile.get("tool_calling") is False


@pytest.mark.usefixtures("gateway")
@pytest.mark.parametrize(
    ("purpose", "host", "sends"),
    [("middleware", "gateway.test", 3), ("chat_refusal_retry", "fallback.test", 1)],
)
async def test_disabling_an_auxiliary_chat_route_preserves_the_main_chat_guard(
    monkeypatch: pytest.MonkeyPatch, purpose: str, host: str, sends: int
) -> None:
    import openai

    from app.agent_runtime.runtime.models import (
        _resolve_middleware_model_params,
        single_send_candidate,
    )

    cfg = _config()
    wire = Provider(503).install(monkeypatch)
    async with model_lifetime():

        def auxiliary() -> Any:
            primary, backup = _build_model_candidates(cfg)
            assert isinstance(getattr(primary, "_lease_guard", None), GatewayGuard)
            if purpose == "chat_refusal_retry":
                return single_send_candidate(cfg, backup)
            [selector] = _resolve_middleware_model_params(
                [
                    {
                        "type": "llm_tool_selector",
                        "params": {"model": f"{cfg.provider}:{cfg.model_name}"},
                    }
                ],
                {cfg.provider: cfg.api_key},
                base_urls={cfg.provider: cfg.base_url},
                cfg=cfg,
            )
            return selector["params"]["model"]

        with monkeypatch.context() as disabled:
            disabled.setattr(settings, "llm_gateway_callers", "chat")
            assert not isinstance(getattr(auxiliary(), "_lease_guard", None), GatewayGuard)

        bound = auxiliary()
        assert isinstance(bound._lease_guard, GatewayGuard)
        assert bound._lease_guard.spec.purpose == purpose
        bound._lease_guard = replace(bound._lease_guard, sleep=no_wait)
        with pytest.raises(openai.InternalServerError):
            await bound.ainvoke("재고")
    assert wire.hosts == [host] * sends
