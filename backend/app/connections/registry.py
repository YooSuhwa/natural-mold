"""Static provider registration is separate from a company's decision to enable it."""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from app.exceptions import NotFoundError
from app.tools.keys import provider_key

from .contracts import ConnectionProvider, ProviderTool
from .providers.moldy import MoldyProvider

_KEY = re.compile(r"[a-z0-9][a-z0-9_.-]*")
_providers: dict[str, ConnectionProvider] = {"moldy": MoldyProvider()}


def validated_tools(
    provider: ConnectionProvider, definition: str, tools: Sequence[ProviderTool]
) -> tuple[ProviderTool, ...]:
    seen: set[str] = set()
    for tool in tools:
        resource = provider_key(provider.key, definition, tool.key)
        if resource in seen:
            raise ValueError("공급자 도구 식별자가 중복됩니다.")
        seen.add(resource)
    return tuple(tools)


def register(provider: ConnectionProvider) -> None:
    key = provider.key
    if key in _providers or len(key) > 40 or not _KEY.fullmatch(key):
        raise ValueError("invalid or duplicate connection provider")
    doc = urlsplit(provider.docs_url)
    if (
        not provider.name.strip()
        or not provider.token_storage.strip()
        or doc.scheme != "https"
        or not doc.hostname
        or doc.username is not None
        or doc.password is not None
    ):
        raise ValueError(
            "connection providers must disclose token storage and privacy documentation"
        )
    if not provider.definitions or any(
        not _KEY.fullmatch(item) or len(item) > 80 or not name.strip()
        for item, name in provider.definitions.items()
    ):
        raise ValueError("invalid connection provider definitions")
    requires = "delegated" if provider.kind == "delegated" else "headers"
    if requires not in provider.capabilities:
        raise ValueError("provider does not support its account type")
    for definition in provider.definitions:
        validated_tools(provider, definition, provider.policy_tools(definition))
    _providers[key] = provider


def unregister(key: str) -> None:
    if key == "moldy":
        raise ValueError("the built-in provider is always available")
    _providers.pop(key, None)


def get_provider(key: str) -> ConnectionProvider:
    provider = _providers.get(key)
    if provider is None:
        raise NotFoundError("connection_provider_not_found", "연결 서비스를 찾지 못했습니다.")
    return provider


def external_providers() -> tuple[ConnectionProvider, ...]:
    return tuple(provider for key, provider in _providers.items() if key != "moldy")
