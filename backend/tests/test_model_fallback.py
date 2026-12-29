"""Build only the previously authorized model candidates."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import patch

import httpx
import pytest

from app.agent_runtime.middleware_registry import build_middleware_instances
from app.agent_runtime.runtime.models import _is_retryable_model_error
from app.agent_runtime.runtime_component_builder import _build_model_with_fallback
from app.agent_runtime.runtime_config import AgentConfig
from app.llm_authz.contract import REASON, VERDICT, Refusal
from app.llm_gateway.errors import can_fallback_on_setup
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


class _FakeChatModel:
    """Stand-in for a LangChain BaseChatModel; behaviour is irrelevant here."""

    def __init__(self, marker: str) -> None:
        self.marker = marker


def _wire_create_model_failures(*, fail_count: int, recoverable: bool = True) -> Any:
    """Raise during setup for the first configured routes."""

    calls: list[tuple[str, str]] = []

    def fake(_cfg, entry, *args, **kwargs):
        provider, model_name = entry["provider"], entry["model_name"]
        calls.append((provider, model_name))
        if len(calls) <= fail_count:
            if recoverable:
                response = httpx.Response(
                    401, request=httpx.Request("POST", "https://example/v1/chat")
                )
                raise httpx.HTTPStatusError(
                    "unauthorized", request=response.request, response=response
                )
            raise TypeError("non-recoverable")
        return _FakeChatModel(marker=f"{provider}/{model_name}")

    return calls, fake


def test_recoverable_classifier_accepts_documented_codes() -> None:
    for status in (401, 403, 404, 408, 409, 429, 500, 502, 503, 504):
        response = httpx.Response(status, request=httpx.Request("POST", "https://example/v1/x"))
        exc = httpx.HTTPStatusError("x", request=response.request, response=response)
        assert can_fallback_on_setup(exc), f"{status} should be recoverable"


@pytest.mark.parametrize(
    ("reason", "may_switch"),
    [(Refusal.CREDENTIAL, True), (Refusal.ROUTE, False), (Refusal.RUN_ENDED, False)],
)
def test_setup_keeps_the_gateways_decision(reason: Refusal, may_switch: bool) -> None:
    request = httpx.Request("POST", "https://gateway.invalid/v1/messages")
    response = httpx.Response(
        403, headers={VERDICT: "denied", REASON: reason.value}, request=request
    )
    assert (
        can_fallback_on_setup(httpx.HTTPStatusError("denied", request=request, response=response))
        is may_switch
    )


@pytest.mark.parametrize(
    ("status", "delay", "retry"),
    [(400, "1", False), (404, "1", False), (429, "35", False), (503, "1", True)],
)
def test_switching_candidate_does_not_retry_the_same_request(
    status: int, delay: str, retry: bool
) -> None:
    request = httpx.Request("POST", "https://provider.invalid/v1/messages")
    response = httpx.Response(status, headers={"Retry-After": delay}, request=request)
    error = httpx.HTTPStatusError("rejected", request=request, response=response)
    (configured,) = build_middleware_instances([{"type": "model_retry", "params": {}}])
    assert can_fallback_on_setup(error)
    assert _is_retryable_model_error(error) is retry
    assert configured.retry_on(error) is retry


def test_recoverable_classifier_rejects_programmer_errors() -> None:
    assert not can_fallback_on_setup(TypeError("bad arg"))
    assert not can_fallback_on_setup(ValueError("bad value"))


def test_recoverable_classifier_accepts_timeout_and_connection() -> None:
    assert can_fallback_on_setup(TimeoutError("slow"))
    assert can_fallback_on_setup(ConnectionError("network"))


def test_executor_chain_uses_fallback_when_primary_fails() -> None:
    calls, fake = _wire_create_model_failures(fail_count=1)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key="fixture",
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            }
        ],
    )
    with patch("app.agent_runtime.runtime.models.build_candidate", side_effect=fake):
        result = _build_model_with_fallback(cfg)
    assert isinstance(result, _FakeChatModel)
    assert result.marker == "anthropic/claude-sonnet"
    assert calls == [("openai", "gpt-4o"), ("anthropic", "claude-sonnet")]


def test_context_window_forwarded_to_create_chat_model() -> None:
    """AgentConfig.context_window → create_chat_model(context_window=...) 배선 (Phase 0)."""
    captured: dict[str, Any] = {}

    def _fake(
        _cfg: AgentConfig, entry: dict[str, Any], *args: Any, **kwargs: Any
    ) -> _FakeChatModel:
        provider, model_name = entry["provider"], entry["model_name"]
        captured.update(kwargs["params"])
        return _FakeChatModel(f"{provider}/{model_name}")

    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai_compatible",
        model_name="gw-model",
        api_key="fixture",
        base_url="https://gw/v1",
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        context_window=1500,
    )
    with patch("app.agent_runtime.runtime.models.build_candidate", side_effect=_fake):
        _build_model_with_fallback(cfg)
    assert captured.get("context_window") == 1500


def test_context_window_absent_when_unset() -> None:
    """context_window 미설정이면 kwarg 자체를 넘기지 않는다 (내부 sub-agent 등 하위호환)."""
    captured: dict[str, Any] = {}

    def _fake(
        _cfg: AgentConfig, entry: dict[str, Any], *args: Any, **kwargs: Any
    ) -> _FakeChatModel:
        provider, model_name = entry["provider"], entry["model_name"]
        captured.update(kwargs["params"])
        return _FakeChatModel(f"{provider}/{model_name}")

    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key="fixture",
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
    )
    with patch("app.agent_runtime.runtime.models.build_candidate", side_effect=_fake):
        _build_model_with_fallback(cfg)
    assert "context_window" not in captured


def test_executor_chain_re_raises_when_all_fail() -> None:
    calls, fake = _wire_create_model_failures(fail_count=3)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key="fixture",
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
            {
                "provider": "google",
                "model_name": "gemini-pro",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
        ],
    )
    with (
        patch("app.agent_runtime.runtime.models.build_candidate", side_effect=fake),
        pytest.raises(httpx.HTTPStatusError),
    ):
        _build_model_with_fallback(cfg)
    assert calls == [
        ("openai", "gpt-4o"),
        ("anthropic", "claude-sonnet"),
        ("google", "gemini-pro"),
    ]


def test_executor_chain_skips_fallback_for_unrecoverable_errors() -> None:
    calls, fake = _wire_create_model_failures(fail_count=1, recoverable=False)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key="fixture",
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            }
        ],
    )
    with (
        patch("app.agent_runtime.runtime.models.build_candidate", side_effect=fake),
        pytest.raises(TypeError),
    ):
        _build_model_with_fallback(cfg)
    assert calls == [("openai", "gpt-4o")]


def test_executor_chain_no_fallback_keeps_legacy_behaviour() -> None:
    calls, fake = _wire_create_model_failures(fail_count=0)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key="fixture",
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=None,
    )
    with patch("app.agent_runtime.runtime.models.build_candidate", side_effect=fake):
        result = _build_model_with_fallback(cfg)
    assert isinstance(result, _FakeChatModel)
    assert result.marker == "openai/gpt-4o"
    assert calls == [("openai", "gpt-4o")]


def test_executor_builds_primary_and_runtime_fallback_candidates() -> None:
    from app.agent_runtime.runtime_component_builder import _build_model_candidates

    calls, fake = _wire_create_model_failures(fail_count=0)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key="fixture",
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
            {
                "provider": "google",
                "model_name": "gemini-pro",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
        ],
    )

    with patch("app.agent_runtime.runtime.models.build_candidate", side_effect=fake):
        candidates = _build_model_candidates(cfg)

    assert [cast(Any, candidate).marker for candidate in candidates] == [
        "openai/gpt-4o",
        "anthropic/claude-sonnet",
        "google/gemini-pro",
    ]
    assert calls == [
        ("openai", "gpt-4o"),
        ("anthropic", "claude-sonnet"),
        ("google", "gemini-pro"),
    ]


def test_default_reliability_has_one_gateway_fallback_and_no_provider_retry() -> None:
    from langchain.agents.middleware import ModelFallbackMiddleware, ModelRetryMiddleware
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from app.agent_runtime.runtime_component_builder import _build_default_reliability_middleware
    from app.llm_gateway.middleware import RouteFallbackMiddleware

    primary = FakeListChatModel(responses=["primary"])
    fallback = FakeListChatModel(responses=["fallback"])
    middleware = _build_default_reliability_middleware([primary, fallback], configured_types=set())
    assert not any(
        isinstance(item, (ModelFallbackMiddleware, ModelRetryMiddleware)) for item in middleware
    )
    [chain] = [item for item in middleware if isinstance(item, RouteFallbackMiddleware)]
    assert chain.fallbacks == (fallback,)
    assert (chain.limits.per_route, chain.limits.total) == (3, 5)
