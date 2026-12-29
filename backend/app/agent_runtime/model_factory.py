"""LLM model factory — wrap provider SDKs in a uniform LangChain interface.

Callers resolve a saved credential per run or carry its ID to the authorization server.
The provider map only exposes environment settings.

"""

from __future__ import annotations

import logging

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI

from app.agent_runtime.model_client_cache import (
    _MODEL_CACHE,
    _MODEL_CACHE_MAXSIZE,
    _api_key_fingerprint,
    _jsonable,
    _model_cache_key,
    _ssl_ctx,
    clear_model_cache,
)
from app.agent_runtime.model_provider_builders import (
    _apply_context_window_profile,
    _apply_gpt5_quirks,
    _apply_openai_compatible_base_url,
    _apply_openai_ssl_clients,
    create_chat_model,
    create_chat_model_for_test,
    supports_sampling,
    supports_temperature,
    supports_top_p,
)
from app.agent_runtime.model_provider_registry import (
    _ENV_FALLBACK,
    _GPT5_DEFAULT_COMPLETION_TOKENS,
    _GPT5_FAMILY_PREFIXES,
    _OPENAI_FAMILY_BASE_URLS,
    _TEST_COMPLETION_TOKEN_CAP,
    PROVIDER_API_KEY_MAP,
    PROVIDER_MAP,
    TEST_COMPLETION_TOKEN_CAP,
    env_provider_keys,
    is_gpt5_family,
)
from app.config import settings

logger = logging.getLogger(__name__)

__all__ = [
    "PROVIDER_API_KEY_MAP",
    "PROVIDER_MAP",
    "TEST_COMPLETION_TOKEN_CAP",
    "create_chat_model",
    "create_chat_model_for_test",
    "clear_model_cache",
    "env_provider_keys",
    "is_gpt5_family",
    "supports_sampling",
    "supports_temperature",
    "supports_top_p",
]
__all__ += ["BaseChatModel", "ChatAnthropic", "ChatGoogleGenerativeAI", "ChatOpenAI", "settings"]
__all__ += ["_ENV_FALLBACK"]
__all__ += ["_GPT5_DEFAULT_COMPLETION_TOKENS"]
__all__ += ["_GPT5_FAMILY_PREFIXES", "_MODEL_CACHE", "_MODEL_CACHE_MAXSIZE"]
__all__ += ["_OPENAI_FAMILY_BASE_URLS", "_TEST_COMPLETION_TOKEN_CAP", "_api_key_fingerprint"]
__all__ += ["_apply_context_window_profile", "_apply_gpt5_quirks"]
__all__ += ["_apply_openai_compatible_base_url", "_apply_openai_ssl_clients"]
__all__ += ["_jsonable"]
__all__ += ["_model_cache_key", "_ssl_ctx"]
