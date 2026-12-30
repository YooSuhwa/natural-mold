"""Organization-opted-in OpenAI prompt routing, scoped to the running chat."""

from __future__ import annotations

import hmac
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import httpx2
from langchain_core.language_models import LanguageModelInput
from pydantic import Field

from app.agent_runtime.gateway_cost import GatewayChatOpenAI
from app.authz.org_context import OrgContext
from app.config import settings
from app.security.key_provider import get_active_key


@dataclass(slots=True)
class _RoutingScope:
    key: str | None


_scope: ContextVar[_RoutingScope | None] = ContextVar("openai_prompt_cache_scope", default=None)


@contextmanager
def conversation_prompt_cache(
    context: OrgContext, conversation_id: UUID, *, run_path: str, enabled: bool | None = None
) -> Iterator[None]:
    key = None
    if enabled is None:
        enabled = context.org_id in settings.openai_prompt_cache_org_ids
    if run_path == "chat" and enabled:
        data = (
            b"moldy:openai-prompt-cache:v1\0"
            + context.tenant_id.bytes
            + context.org_id.bytes
            + conversation_id.bytes
        )
        key = hmac.digest(get_active_key().raw, data, "sha256").hex()
    current = _RoutingScope(key)
    token = _scope.set(current)
    try:
        yield
    finally:
        current.key = None
        _scope.reset(token)


def official_openai_base(base: object) -> bool:
    if not isinstance(base, (str, httpx2.URL)):
        return False
    try:
        url = httpx.URL(str(base))
    except httpx.InvalidURL:
        return False
    return url in _OPENAI_URLS


def _openai_host(base: object) -> bool:
    """OpenAI has an address for each region, such as ``eu.api.openai.com``."""
    try:
        host = httpx.URL(str(base)).host
    except httpx.InvalidURL:
        return False
    return host == "api.openai.com" or host.endswith(".api.openai.com")


_OPENAI_URLS = frozenset(httpx.URL(f"https://api.openai.com/v1{suffix}") for suffix in ("", "/"))


def prompt_cache_options(provider: str, base_url: object, configured_key: object) -> dict[str, Any]:
    """Only opt the canonical provider model into the per-send scope lookup."""
    if provider != "openai" or not official_openai_base(base_url):
        return {}
    options: dict[str, Any] = {"cache_routing_supported": True}
    if isinstance(configured_key, str):
        options["configured_prompt_cache_key"] = configured_key
    return options


def stored_answer_options(provider: str, base_url: object) -> dict[str, Any]:
    """OpenAI rejects the field that asks a gateway for an answer it has not stored."""
    if provider != "openai_compatible" or _openai_host(base_url):
        return {}
    return {"stores_answers": True}


class ConversationCacheChatOpenAI(GatewayChatOpenAI):
    """Add routing only to the outgoing payload, never the shared model defaults."""

    cache_routing_supported: bool = Field(default=False, exclude=True, repr=False)
    configured_prompt_cache_key: str | None = Field(default=None, exclude=True, repr=False)

    def _get_request_payload(
        self, input_: LanguageModelInput, *, stop: list[str] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        scope = _scope.get()
        if not self.cache_routing_supported or scope is None or scope.key is None:
            return payload
        if not all(
            official_openai_base(getattr(root, "base_url", None))
            for root in (self.root_client, self.root_async_client)
        ):
            return payload
        extra_body = payload.get("extra_body")
        if isinstance(extra_body, Mapping) and "prompt_cache_key" in extra_body:
            return payload
        key = self.configured_prompt_cache_key
        payload.setdefault("prompt_cache_key", key if key is not None else scope.key)
        return payload
