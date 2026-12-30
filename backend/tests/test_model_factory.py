"""Tests for app.agent_runtime.model_factory — LLM provider instantiation."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from tests.authz.lease_provider_wire import model_for


@pytest.fixture(autouse=True)
def _clear_model_cache_between_tests():
    from app.agent_runtime.model_factory import clear_model_cache

    clear_model_cache()
    yield
    clear_model_cache()


class TestCreateChatModel:
    """Tests for create_chat_model()."""

    def test_openai_provider(self):
        mock_cls = MagicMock()
        with (
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                {"openai": mock_cls},
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            result = create_chat_model("openai", "gpt-4o", api_key="sk-test")

        mock_cls.assert_called_once()
        kwargs = mock_cls.call_args[1]
        assert kwargs["model"] == "gpt-4o"
        assert kwargs["api_key"] == "sk-test"
        assert result is mock_cls.return_value

    def test_anthropic_provider(self):
        mock_cls = MagicMock()
        with (
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                {"anthropic": mock_cls},
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            result = create_chat_model("anthropic", "claude-3-opus", api_key="sk-ant-test")

        mock_cls.assert_called_once()
        kwargs = mock_cls.call_args[1]
        assert kwargs["model"] == "claude-3-opus"
        assert kwargs["api_key"] == "sk-ant-test"
        assert result is mock_cls.return_value

    def test_google_provider(self):
        mock_cls = MagicMock()
        with (
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                {"google": mock_cls},
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            result = create_chat_model("google", "gemini-pro", api_key="goog-key")

        mock_cls.assert_called_once()
        kwargs = mock_cls.call_args[1]
        assert kwargs["model"] == "gemini-pro"
        assert kwargs["api_key"] == "goog-key"
        assert result is mock_cls.return_value

    def test_unknown_provider_defaults_to_openai_class(self):
        """Unknown provider should fall back to ChatOpenAI (the default in .get())."""
        from app.agent_runtime.model_factory import PROVIDER_MAP

        assert "ollama" not in PROVIDER_MAP

    def test_unknown_provider_uses_default(self):
        """Unknown provider dispatches to the ChatOpenAI default."""
        mock_cls = MagicMock()
        with (
            patch("app.agent_runtime.model_factory.ChatOpenAI", mock_cls),
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                clear=True,
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            result = create_chat_model("ollama", "llama3", api_key="test-key")

        mock_cls.assert_called_once()
        kwargs = mock_cls.call_args[1]
        assert kwargs["model"] == "llama3"
        assert result is mock_cls.return_value

    def test_with_base_url(self):
        mock_cls = MagicMock()
        with patch.dict(
            "app.agent_runtime.model_factory.PROVIDER_MAP",
            {"openai": mock_cls},
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model("openai", "gpt-4o", api_key="k", base_url="http://localhost:11434")

        kwargs = mock_cls.call_args[1]
        assert kwargs["base_url"] == "http://localhost:11434"

    def test_no_base_url_pins_canonical_endpoint(self):
        """openai provider + base_url 미지정 → canonical OpenAI endpoint 강제.

        OS env ``OPENAI_BASE_URL`` 우회 차단 가드 (RunPod proxy / 사내 헬퍼
        등으로 export 해도 OpenAI 본 endpoint 로 라우팅).
        """
        mock_cls = MagicMock()
        with patch.dict(
            "app.agent_runtime.model_factory.PROVIDER_MAP",
            {"openai": mock_cls},
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model("openai", "gpt-4o", api_key="k")

        kwargs = mock_cls.call_args[1]
        assert kwargs["base_url"] == "https://api.openai.com/v1"

    def test_api_key_none_falls_back_to_settings(self):
        """api_key=None일 때 PROVIDER_API_KEY_MAP의 settings 키로 fallback.

        새 langchain-anthropic / langchain-openai은 pydantic strict로 None을 거부하므로
        명시 fallback 후 None이면 kwargs에서 제외 (라이브러리 환경변수 fallback).
        """
        mock_cls = MagicMock()
        with (
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                {"openai": mock_cls},
            ),
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_API_KEY_MAP",
                {"openai": "settings-fallback"},
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model("openai", "gpt-4o", api_key=None)

        kwargs = mock_cls.call_args[1]
        assert kwargs["api_key"] == "settings-fallback"

    def test_api_key_none_with_no_settings_excluded_from_kwargs(self):
        """api_key 인자도 None, settings도 None이면 kwargs에서 아예 제외 (라이브러리가
        환경변수로 직접 잡게)."""
        mock_cls = MagicMock()
        with (
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                {"openai": mock_cls},
            ),
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_API_KEY_MAP",
                {"openai": None},
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model("openai", "gpt-4o", api_key=None)

        kwargs = mock_cls.call_args[1]
        assert "api_key" not in kwargs

    def test_api_key_none_can_disable_settings_fallback(self):
        """User-facing runtime can opt out of env/system fallback entirely."""
        mock_cls = MagicMock()
        with (
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                {"openai": mock_cls},
            ),
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_API_KEY_MAP",
                {"openai": "settings-fallback"},
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model(
                "openai",
                "gpt-4o",
                api_key=None,
                allow_env_fallback=False,
            )

        kwargs = mock_cls.call_args[1]
        assert "api_key" not in kwargs

    def test_explicit_api_key_overrides_settings(self):
        """Explicit api_key parameter should take precedence over settings."""
        mock_cls = MagicMock()
        with (
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_MAP",
                {"openai": mock_cls},
            ),
            patch.dict(
                "app.agent_runtime.model_factory.PROVIDER_API_KEY_MAP",
                {"openai": "settings-key"},
            ),
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model("openai", "gpt-4o", api_key="explicit-key")

        kwargs = mock_cls.call_args[1]
        assert kwargs["api_key"] == "explicit-key"

    def test_reuses_cached_model_for_same_config(self):
        mock_cls = MagicMock()
        mock_cls.side_effect = [MagicMock(name="first"), MagicMock(name="second")]
        with patch.dict(
            "app.agent_runtime.model_factory.PROVIDER_MAP",
            {"openai": mock_cls},
        ):
            from app.agent_runtime.model_factory import clear_model_cache, create_chat_model

            clear_model_cache()
            first = create_chat_model("openai", "gpt-4o", api_key="sk-same")
            second = create_chat_model("openai", "gpt-4o", api_key="sk-same")
            clear_model_cache()

        assert first is second
        assert mock_cls.call_count == 1

    def test_cache_key_uses_api_key_fingerprint(self):
        mock_cls = MagicMock()
        mock_cls.side_effect = [MagicMock(name="first"), MagicMock(name="second")]
        with patch.dict(
            "app.agent_runtime.model_factory.PROVIDER_MAP",
            {"openai": mock_cls},
        ):
            from app.agent_runtime.model_factory import clear_model_cache, create_chat_model

            clear_model_cache()
            first = create_chat_model("openai", "gpt-4o", api_key="sk-one")
            second = create_chat_model("openai", "gpt-4o", api_key="sk-two")
            clear_model_cache()

        assert first is not second
        assert mock_cls.call_count == 2


class TestCreateChatModelGpt5Family:
    """Tests for ``create_chat_model`` GPT-5 / o-series reasoning model guard.

    Reasoning models (gpt-5*, o1*, o3*, o4*) reject ``max_tokens`` and
    non-default ``temperature`` from the OpenAI Chat Completions API. They
    also burn output tokens on hidden reasoning chains, so a tight cap
    leaves the visible ``content`` empty even when the API responds 200 OK.
    """

    @staticmethod
    def _patched_create(model_name: str, **extra):
        from unittest.mock import MagicMock, patch

        mock_cls = MagicMock()
        with patch.dict(
            "app.agent_runtime.model_factory.PROVIDER_MAP",
            {"openai": mock_cls},
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model("openai", model_name, api_key="sk-test", **extra)
        return mock_cls.call_args[1]

    def test_gpt5_drops_max_tokens_and_forwards_max_completion_tokens(self):
        kwargs = self._patched_create("gpt-5.5-2026-04-23", max_tokens=512)
        assert "max_tokens" not in kwargs
        assert kwargs["max_completion_tokens"] == 512

    def test_gpt5_drops_non_default_temperature(self):
        kwargs = self._patched_create("gpt-5", temperature=0.7)
        assert "temperature" not in kwargs

    def test_gpt5_default_completion_tokens_when_caller_omits_cap(self):
        """No max_tokens passed → default 4096 to avoid empty content regression."""
        kwargs = self._patched_create("gpt-5")
        assert kwargs["max_completion_tokens"] == 4096

    def test_o3_family_also_guarded(self):
        kwargs = self._patched_create("o3-mini")
        assert "max_tokens" not in kwargs
        assert kwargs["max_completion_tokens"] == 4096

    def test_non_gpt5_keeps_max_tokens_top_level(self):
        """gpt-4o is NOT a reasoning family — max_tokens stays as-is."""
        kwargs = self._patched_create("gpt-4o", max_tokens=256)
        assert kwargs["max_tokens"] == 256
        assert "max_completion_tokens" not in kwargs

    def test_gpt5_no_userwarning_from_model_kwargs(self):
        """``max_completion_tokens`` 는 top-level — model_kwargs 안에 들어가면
        LangChain 이 UserWarning 후 제거하므로 OpenAI 에 forward 되지 않는다."""
        kwargs = self._patched_create("gpt-5.5", max_tokens=200)
        model_kw = kwargs.get("model_kwargs", {})
        assert "max_completion_tokens" not in model_kw


class TestCreateChatModelBaseUrlGuard:
    """``OPENAI_BASE_URL`` env 우회 차단 가드.

    ChatOpenAI 가 base_url 미지정 시 OpenAI Python SDK 가 ``OPENAI_BASE_URL``
    env 로 fallback. 사용자 셸이 RunPod proxy / Claude Code helper / 사내
    프록시로 export 해놓으면 OpenAI 본 endpoint 가 아닌 엉뚱한 호스트로
    라우팅되어 404 회귀. provider 별 canonical endpoint 명시 set 으로 차단.
    """

    @staticmethod
    def _patched_create(provider: str, model_name: str, base_url=None):
        from unittest.mock import MagicMock, patch

        mock_cls = MagicMock()
        with patch.dict(
            "app.agent_runtime.model_factory.PROVIDER_MAP",
            {provider: mock_cls},
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model(provider, model_name, api_key="sk-test", base_url=base_url)
        return mock_cls.call_args[1]

    def test_openai_base_url_pinned_when_caller_omits(self):
        """openai provider + base_url 미지정 → canonical endpoint 강제 (RunPod env 차단)."""
        kwargs = self._patched_create("openai", "gpt-5.5")
        assert kwargs["base_url"] == "https://api.openai.com/v1"

    def test_openrouter_base_url_pinned_when_caller_omits(self):
        """openrouter provider 도 같은 가드 — qwen/llama/* 같은 OpenRouter 모델."""
        kwargs = self._patched_create("openrouter", "qwen/qwen3.6-27b")
        assert kwargs["base_url"] == "https://openrouter.ai/api/v1"

    def test_explicit_base_url_takes_precedence(self):
        """caller 가 base_url 명시 → 가드 우회 (사용자 의도 보존)."""
        custom = "https://custom.proxy.example/v1"
        kwargs = self._patched_create("openai", "gpt-4o", base_url=custom)
        assert kwargs["base_url"] == custom

    def test_compatible_model_without_base_url_rejects_sdk_env_fallback(self, monkeypatch):
        monkeypatch.setenv("OPENAI_BASE_URL", "https://unrelated.example/v1")
        with pytest.raises(ValueError, match="require an explicit base_url"):
            self._patched_create("openai_compatible", "custom-model")

    def test_anthropic_no_base_url_pin(self):
        """anthropic 은 ChatOpenAI 가 아니므로 base_url 가드 영향 없음."""
        kwargs = self._patched_create("anthropic", "claude-sonnet-4-6")
        assert "base_url" not in kwargs


class TestContextWindowProfileInjection:
    """Phase 0 — context_window → model.profile['max_input_tokens'] 주입.

    deepagents 자동 SummarizationMiddleware 의 compute_summarization_defaults
    가 우리 단일 source(context_window)를 임계값으로 쓰게 한다.
    """

    def test_context_window_not_forwarded_to_model_constructor(self):
        """context_window 는 profile 주입용이지 모델 생성 kwarg 가 아니다 — 누수 금지."""
        mock_cls = MagicMock()
        with patch.dict(
            "app.agent_runtime.model_factory.PROVIDER_MAP",
            {"openai_compatible": mock_cls},
        ):
            from app.agent_runtime.model_factory import create_chat_model

            create_chat_model(
                "openai_compatible",
                "gw-model",
                api_key="sk-x",
                base_url="https://gw/v1",
                context_window=1500,
            )
        kwargs = mock_cls.call_args[1]
        assert "context_window" not in kwargs

    def test_profileless_model_flips_to_fraction_trigger(self):
        """openai_compatible(프로필 없음): cw 주입 → 고정 170k → ('fraction', 0.85)."""
        from deepagents.middleware.summarization import compute_summarization_defaults

        from app.agent_runtime.model_factory import create_chat_model

        model = create_chat_model(
            "openai_compatible",
            "gw-model",
            api_key="sk-x",
            base_url="https://gw/v1",
            context_window=1500,
        )
        assert (model.profile or {}).get("max_input_tokens") == 1500
        assert compute_summarization_defaults(model)["trigger"] == ("fraction", 0.85)

    def test_no_context_window_keeps_default_threshold(self):
        """cw 미지정: 프로필 그대로 → 기존 동작 보존(profile-less = 고정 170k)."""
        from deepagents.middleware.summarization import compute_summarization_defaults

        from app.agent_runtime.model_factory import create_chat_model

        model = create_chat_model(
            "openai_compatible",
            "gw-model",
            api_key="sk-x",
            base_url="https://gw/v1",
        )
        assert model.profile is None
        assert compute_summarization_defaults(model)["trigger"] == ("tokens", 170000)

    def test_our_window_overrides_builtin_profile(self):
        """정식 모델(내장 프로필 보유)도 우리 cw 가 단일 source 로 override."""
        from app.agent_runtime.model_factory import create_chat_model

        model = create_chat_model(
            "anthropic", "claude-sonnet-4-6", api_key="sk-x", context_window=200000
        )
        assert (model.profile or {}).get("max_input_tokens") == 200000

    def test_distinct_windows_are_not_cache_shared(self):
        """cw 가 다르면 캐시 슬롯 분리 — tiny-window 빌드가 운영 인스턴스를 오염시키지 않는다."""
        from app.agent_runtime.model_factory import create_chat_model

        small = create_chat_model(
            "openai_compatible",
            "same",
            api_key="sk-x",
            base_url="https://gw/v1",
            context_window=1500,
        )
        big = create_chat_model(
            "openai_compatible",
            "same",
            api_key="sk-x",
            base_url="https://gw/v1",
            context_window=200000,
        )
        assert small is not big
        assert (small.profile or {}).get("max_input_tokens") == 1500
        assert (big.profile or {}).get("max_input_tokens") == 200000

    def test_invalid_window_is_ignored(self):
        """0/음수/비정수 cw 는 무시 — profile 주입 안 함."""
        from app.agent_runtime.model_factory import create_chat_model

        model = create_chat_model(
            "openai_compatible",
            "gw-model",
            api_key="sk-x",
            base_url="https://gw/v1",
            context_window=0,
        )
        assert model.profile is None


def test_opus_high_uses_adaptive_thinking_on_compatible_gateway():
    from langchain_openai import ChatOpenAI

    from app.agent_runtime.model_factory import create_chat_model

    def build(name: str, **params):
        instance = create_chat_model(
            "openai_compatible",
            name,
            api_key="test",
            base_url="https://example.test/v1",
            temperature=0.7,
            top_p=0.8,
            max_tokens=16000,
            **params,
        )

        assert isinstance(instance, ChatOpenAI)
        return instance

    model = build("claude-opus-5-5", reasoning_effort="high")
    payload = model._get_request_payload("hello")
    assert payload["extra_body"] == {
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "high"},
    }
    assert not {"temperature", "top_p", "reasoning_effort"} & payload.keys()
    default = build("claude-opus-5-5")
    assert default is not model
    assert not {"temperature", "top_p"} & default._get_request_payload("hello").keys()
    assert not default.extra_body
    other = build("other", reasoning_effort="high")
    assert other.temperature == 0.7
    assert not other.extra_body


GATEWAY = "https://gateway.example.test/v1"
SAMPLING = {
    "gateway": ("openai_compatible", "claude-sonnet-5-5", GATEWAY, False),
    "gateway-older": ("openai_compatible", "claude-sonnet-4-6", GATEWAY, True),
    "openrouter": ("openrouter", "anthropic/claude-sonnet-5.5", None, False),
    "openrouter-older": ("openrouter", "anthropic/claude-opus-4.6", None, True),
    "anthropic": ("anthropic", "claude-sonnet-5-5", None, False),
    "anthropic-older": ("anthropic", "claude-sonnet-4-5", None, True),
}
sampling = pytest.mark.parametrize(
    ("provider", "model_name", "base_url", "supported"), SAMPLING.values(), ids=SAMPLING
)


def sent_by(model: Any) -> dict[str, Any]:
    """The body of the request. The Anthropic client passes a temperature in ``extra_body``."""
    payload = model._get_request_payload("hello")
    return payload | (payload.get("extra_body") or {})


@pytest.mark.parametrize("leased", [False, True], ids=["chat", "leased"])
@sampling
async def test_a_saved_temperature_is_sent_only_to_a_model_that_takes_it(
    provider: str, model_name: str, base_url: str | None, supported: bool, leased: bool
):
    async with model_for(
        leased, provider, base_url, model_name, temperature=0.7, top_p=0.8
    ) as model:
        sent = sent_by(model)

    assert sent["model"] == model_name
    assert sent.get("temperature") == (0.7 if supported else None)
    if not supported:
        assert "top_p" not in sent


@pytest.mark.parametrize("leased", [False, True], ids=["chat", "leased"])
@pytest.mark.parametrize("saved", [{"temperature": 0.7, "top_p": 0.8}, {"top_p": 0.8}])
@pytest.mark.parametrize(
    ("provider", "model_name", "temperature", "top_p"),
    [
        ("openai", "gpt-5", False, False),
        ("openai", "gpt-5-mini", False, False),
        ("openai", "gpt-5-nano-2025-08-07", False, False),
        ("openai", "gpt-5-pro", False, False),
        ("openai", "gpt-5.5", False, False),
        ("openai", "gpt-5.6-sol", False, False),
        ("openai", "o1", False, False),
        ("openai", "o3-mini", False, False),
        ("openai", "o4-mini", False, False),
        ("openai", "gpt-5.1", False, True),
        ("openai", "gpt-5.2-2025-12-11", False, True),
        ("openai", "gpt-5.4", False, True),
        ("openai", "gpt-5.4-mini", False, True),
        ("openai", "gpt-5.4-nano-2026-03-17", False, True),
        ("openai", "gpt-5-chat-latest", False, True),
        ("openai", "gpt-4o", True, True),
        ("openai_compatible", "gpt-5-mini", False, True),
        ("openai_compatible", "gpt-5-chat-latest", True, True),
        ("openrouter", "openai/gpt-5-mini", True, True),
        ("openrouter", "anthropic/claude-sonnet-5.5", False, False),
        ("openrouter", "anthropic/claude-opus-4.6", True, True),
        ("anthropic", "claude-sonnet-5-5", False, False),
        ("anthropic", "claude-opus-4-6", True, False),
        ("anthropic", "claude-opus", False, False),
    ],
)
async def test_the_settings_screen_offers_what_the_request_sends(
    provider: str,
    model_name: str,
    temperature: bool,
    top_p: bool,
    saved: dict[str, float],
    leased: bool,
):
    from app.agent_runtime.model_factory import supports_temperature, supports_top_p

    base_url = GATEWAY if provider == "openai_compatible" else None
    async with model_for(leased, provider, base_url, model_name, **saved) as model:
        sent = sent_by(model)

    assert supports_temperature(provider, model_name) is temperature
    assert supports_top_p(provider, model_name) is top_p
    if temperature:
        assert sent.get("temperature") == saved.get("temperature")
    else:
        assert sent.get("temperature", 1) == 1
    assert sent.get("top_p") == (saved["top_p"] if top_p else None)


@sampling
def test_a_connection_check_sends_a_temperature_only_to_a_model_that_takes_it(
    provider: str, model_name: str, base_url: str | None, supported: bool
):
    from app.agent_runtime.model_factory import create_chat_model_for_test
    from app.services.model_test import _provider_wire_shape

    args = {
        "provider": provider,
        "model_name": model_name,
        "api_key": "test",
        "base_url": base_url,
    }
    _, _, shown = _provider_wire_shape(**args)
    for sent in (sent_by(create_chat_model_for_test(**args)), shown):
        assert sent["model"] == model_name
        assert sent.get("temperature") == (0 if supported else None)


@pytest.mark.parametrize(
    ("model_name", "supported"),
    [
        ("claude-opus-4-7", False),
        ("claude-opus-5-5", False),
        ("claude-sonnet-5", False),
        ("claude-haiku-5-5-20260901", False),
        ("claude-fable-5-2", False),
        ("claude-mythos-preview", False),
        ("claude-opus-latest", False),
        ("~anthropic/claude-sonnet-latest", False),
        ("claude-opus", False),
        ("anthropic/claude-sonnet", False),
        ("anthropic/claude-sonnet:thinking", False),
        ("Claude-Haiku", False),
        ("claude-sonnet[1m]", False),
        ("claude-opus@20260601", False),
        ("claude-opus-prod-2", False),
        ("Claude-Opus-4.7", False),
        ("anthropic/claude-opus-4.7:thinking", False),
        ("anthropic/claude-4.8-opus-20260601", False),
        ("bedrock/us.anthropic.claude-opus-4-7-v1:0", False),
        ("vertex_ai/claude-opus-5-5@20260901", False),
        ("opus-5-5", False),
        ("claude_haiku_5_5", False),
        ("opus", False),
        ("anthropic/sonnet-latest", False),
        ("opus-1m", False),
        ("haiku-latest", False),
        ("opus-mt-en-ko", True),
        ("vendor/opus-coder", True),
        ("mythos-chat", True),
        ("haiku-writer", True),
        ("claude-opus-4-6", True),
        ("sonnet-4-6", True),
        ("claude-sonnet-4-20250514", True),
        ("claude-haiku-4-5@20251001", True),
        ("claude-3-5-sonnet-20241022", True),
        ("claude-3-5-sonnet-latest", True),
        ("claude-sonnet-4-64k", True),
        ("anthropic/claude-3.7-sonnet", True),
        ("claude-instant-1.2", True),
        ("claude-2.1", True),
        ("claude-instant-v1", True),
        ("bedrock/anthropic.claude-v2", True),
        ("gpt-4o", True),
        ("google/gemini-3-pro", True),
    ],
)
def test_claude_models_since_4_7_take_no_temperature(model_name: str, supported: bool):
    from app.agent_runtime.model_factory import supports_sampling

    assert supports_sampling(model_name) is supported


@pytest.mark.parametrize(
    ("provider", "model_name", "waits"),
    [
        ("openai", "gpt-4o", True),
        ("openai_compatible", "gateway-model", True),
        ("anthropic", "claude-sonnet-5-5", True),
        ("google", "gemini-2.5-flash", False),
    ],
)
def test_a_silent_model_server_does_not_hold_the_answer_forever(
    provider: str, model_name: str, waits: bool
) -> None:
    """Google's SDK would end a long answer that is still arriving, so it gets no limit."""
    from app.agent_runtime.model_factory import create_chat_model

    model = create_chat_model(provider, model_name, api_key="k", base_url="https://model.test/v1")

    limit = getattr(model, "default_request_timeout", None) or getattr(model, "timeout", None)
    limit = limit or getattr(model, "request_timeout", None)
    assert (limit is not None and 0 < limit < 3600) if waits else limit is None
    assert getattr(model, "stream_chunk_timeout", limit) == limit
