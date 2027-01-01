"""Provider registry and env-derived API key fallback for chat models."""

from __future__ import annotations

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI

from app.agent_runtime.claude_cache_marks import ClaudeCacheMarks
from app.agent_runtime.gateway_cost import GatewayChatOpenAI
from app.agent_runtime.openai_prompt_cache import ConversationCacheChatOpenAI
from app.agent_runtime.openrouter_session import OpenRouterSession
from app.agent_runtime.tool_choice import OptionalToolChoice
from app.config import settings


class ClaudeChatAnthropic(OptionalToolChoice, ChatAnthropic):
    """Anthropic's own connection."""


class RoutedChatOpenAI(OptionalToolChoice, ClaudeCacheMarks, OpenRouterSession, ChatOpenAI):
    """OpenRouter and other OpenAI-form routes, which can serve a Claude model."""


PROVIDER_MAP: dict[str, type[BaseChatModel]] = {
    "openai": ConversationCacheChatOpenAI,
    "anthropic": ClaudeChatAnthropic,
    "google": ChatGoogleGenerativeAI,
    "custom": RoutedChatOpenAI,
    "openrouter": RoutedChatOpenAI,
    "openai_compatible": GatewayChatOpenAI,
}

if settings.e2e_scripted_model_enabled:
    if settings.app_env == "production":
        raise RuntimeError("E2E scripted model cannot run in production")
    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel

    PROVIDER_MAP["e2e_scripted"] = E2EScriptedChatModel


_ENV_FALLBACK: dict[str, str] = {
    "openai": settings.openai_api_key,
    "anthropic": settings.anthropic_api_key,
    "google": settings.google_api_key,
    "openrouter": settings.openrouter_api_key,
}

PROVIDER_API_KEY_MAP = _ENV_FALLBACK


def local_provider_key(provider: str) -> str | None:
    """Cloud workers must use a saved credential for direct provider calls."""
    if settings.llm_gateway_transport == "agentgateway" and provider != "openrouter":
        return None
    return PROVIDER_API_KEY_MAP.get(provider) or None


def env_provider_keys() -> dict[str, str | None]:
    """Return the env-var fallback map. Used by ``provider_api_keys`` paths."""

    return {provider: local_provider_key(provider) for provider in PROVIDER_API_KEY_MAP}


_GPT5_FAMILY_PREFIXES: tuple[str, ...] = ("gpt-5", "o1", "o3", "o4")

_GPT5_DEFAULT_COMPLETION_TOKENS = 4096


def is_gpt5_family(provider: str, model_name: str) -> bool:
    """OpenAI GPT-5 / o-series 가족 — ``max_completion_tokens`` 강제, temperature lock.

    Public so other modules (e.g. ``app.services.model_test``) share the
    single source of truth (ADR-014). raw curl preview 와 런타임 wire 가
    drift 하지 않도록 한 곳에서만 판정.
    """

    if provider != "openai":
        return False
    name = (model_name or "").lower()
    return any(name.startswith(p) for p in _GPT5_FAMILY_PREFIXES)


TEST_COMPLETION_TOKEN_CAP = 200
_TEST_COMPLETION_TOKEN_CAP = TEST_COMPLETION_TOKEN_CAP


_IDLE_TIMEOUT_SECONDS = 600.0


def idle_timeout_options(provider: str) -> dict[str, float]:
    """How long a model server may send nothing; it never limits an answer that is arriving.

    LangChain turns off the OpenAI and Anthropic SDKs' own ten minutes and ends a stream after
    two minutes without a chunk, which a model that thinks can need. Google's SDK reads the
    option as a limit on the whole answer, so its models get none.
    """
    if provider == "google":
        return {}
    return {"timeout": _IDLE_TIMEOUT_SECONDS, "stream_chunk_timeout": _IDLE_TIMEOUT_SECONDS}


_OPENAI_FAMILY_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
