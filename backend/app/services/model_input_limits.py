"""The input limit on record for a model, in the data of each library and in the catalog."""

from __future__ import annotations

from langchain_anthropic.data._profiles import _PROFILES as ANTHROPIC
from langchain_google_genai.data._profiles import _PROFILES as GOOGLE
from langchain_openai.data._profiles import _PROFILES as OPENAI

from app.services.model_metadata import listed_input_limit

_LIBRARIES = {"anthropic": ANTHROPIC, "openai": OPENAI, "google": GOOGLE, "google_genai": GOOGLE}


def library_input_limits(provider: str, model_name: str) -> list[int]:
    """What the provider's library says, or every library for a provider without one."""
    own = _LIBRARIES.get(provider)
    stated = [
        profiles.get(model_name, {}).get("max_input_tokens")
        for profiles in ([own] if own else _LIBRARIES.values())
    ]
    return [limit for limit in stated if isinstance(limit, int) and limit > 0]


def known_input_limit(provider: str, model_name: str) -> int | None:
    """The lowest input limit on record for this exact name, or None when none is recorded."""
    limits = library_input_limits(provider, model_name)
    if listed := listed_input_limit(provider, model_name):
        limits.append(listed)
    return min(limits, default=None)
