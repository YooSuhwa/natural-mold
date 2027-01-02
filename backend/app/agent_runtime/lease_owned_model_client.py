"""Lease-owned HTTP clients and OpenAI-family / Anthropic lease models (internal I12).

Each lease model gets brand-new HTTP clients built here — never the
langchain default client caches and never internal I2's shared model cache —
with transport retries ``0`` and SDK ``max_retries=0``. The only retry is the
application loop in :mod:`app.agent_runtime.lease_bound_model`.

``_new_async_transport`` / ``_new_sync_transport`` are the private, test-only
transport-constructor seam (looked up at call time); the public factory API
accepts no caller client or transport.

Proxy policy: every owned client is built on an explicit transport, so httpx
ignores ``HTTP(S)_PROXY``/``ALL_PROXY`` environment proxies (it only mounts
env proxies when no transport is given). An ``OPENAI_PROXY`` environment value
would make ``ChatOpenAI`` build its own proxied client, so it is rejected as
``provider_transport_not_single_send`` instead of being honoured.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cached_property
from types import ModuleType
from typing import Any, ClassVar

import anthropic
import httpx
import httpx2
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessageChunk
from langchain_core.messages.ai import UsageMetadata, subtract_usage
from langchain_core.outputs import ChatGenerationChunk
from pydantic import BaseModel, PrivateAttr

from app.agent_runtime.lease_bound_model import (
    LeaseBoundChatModelMixin,
    LeaseProviderTransportError,
    LeaseSendGuard,
)
from app.agent_runtime.model_client_cache import _ssl_ctx
from app.agent_runtime.openai_prompt_cache import ConversationCacheChatOpenAI
from app.agent_runtime.tool_choice import OptionalToolChoice

_public_route: ContextVar[bool] = ContextVar("public_model_route", default=False)


@contextlib.contextmanager
def public_model_route() -> Iterator[None]:
    """Direct provider clients must enforce the outbound address policy at connect time."""
    token = _public_route.set(True)
    try:
        yield
    finally:
        _public_route.reset(token)


def _new_async_transport(lib: ModuleType) -> Any:
    transport = lib.AsyncHTTPTransport(retries=0, verify=_ssl_ctx)
    if not _public_route.get():
        return transport
    from app.outbound.transport import GuardTransport, PinnedBackend, pin

    backend = transport._pool._network_backend  # noqa: SLF001 - keep the SDK's httpcore version
    pin(transport, PinnedBackend(backend))
    return GuardTransport(transport, https_only=True)


def _new_sync_transport(lib: ModuleType) -> Any:
    return lib.HTTPTransport(retries=0, verify=_ssl_ctx)


def new_owned_async_client(lib: ModuleType = httpx) -> Any:
    """A fresh async client on a zero-retry transport (call-time seam lookup).

    ``lib`` is ``httpx`` for Google and ``httpx2`` for the OpenAI and Anthropic
    SDKs: each SDK takes the client type of the library it is built on.
    """

    return lib.AsyncClient(transport=_new_async_transport(lib))


def new_owned_sync_client(lib: ModuleType = httpx) -> Any:
    return lib.Client(transport=_new_sync_transport(lib))


ANTHROPIC_CANONICAL_BASE_URL = "https://api.anthropic.com"


def close_unused_owned(aclose: Callable[[], Awaitable[None]]) -> None:
    """Close never-used owned clients from synchronous construction-failure paths.

    The clients have sent nothing, so they hold no connections bound to any
    event loop; a private loop on a short-lived thread runs the normal async
    close without touching the caller's (possibly running) loop. Cleanup
    errors never mask the construction error being propagated.
    """

    def run() -> None:
        with contextlib.suppress(Exception):
            asyncio.run(_await(aclose))

    worker = threading.Thread(target=run, name="lease-owned-client-close")
    worker.start()
    worker.join()


async def _await(aclose: Callable[[], Awaitable[None]]) -> None:
    await aclose()


@dataclass(eq=False, slots=True)
class OwnedHttpClients:
    """The exact clients one lease model owns; each side closes at most once."""

    async_client: Any
    sync_client: Any = None
    _async_closed: bool = field(default=False, init=False)
    _sync_closed: bool = field(default=False, init=False)

    @classmethod
    def fresh(cls) -> OwnedHttpClients:
        return cls(
            async_client=new_owned_async_client(httpx2), sync_client=new_owned_sync_client(httpx2)
        )

    async def aclose(self) -> None:
        if self.sync_client is not None and not self._sync_closed:
            self._sync_closed = True
            self.sync_client.close()
        if not self._async_closed:
            self._async_closed = True
            await self.async_client.aclose()


class LeaseChatOpenAI(LeaseBoundChatModelMixin, ConversationCacheChatOpenAI):
    """``ChatOpenAI`` bound to one lease guard and its own HTTP clients."""

    _resends: ClassVar[bool] = False
    _lease_guard: LeaseSendGuard | None = PrivateAttr(default=None)


def _cache_write_lengths(split: Any, total: int | None) -> Any:
    """Carry the five-minute and one-hour split over to a later total that comes without one.

    Claude takes one-hour blocks before five-minute ones, so writes that were added since belong
    to five minutes unless every earlier write was kept for an hour.
    """
    if not split or total is None:
        return split
    counts = split.model_dump() if isinstance(split, BaseModel) else split
    hour = counts.get("ephemeral_1h_input_tokens") or 0
    five = counts.get("ephemeral_5m_input_tokens") or 0
    if hour + five != total:
        hour = total if hour and not five else min(hour, total)
    return {"ephemeral_1h_input_tokens": hour, "ephemeral_5m_input_tokens": total - hour}


class _AnthropicUsage(OptionalToolChoice, ChatAnthropic):
    """Carry forward optional inputs, then emit only the increase in cumulative usage."""

    _previous: Any = PrivateAttr(default=None)
    _reported: UsageMetadata | None = PrivateAttr(default=None)

    def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        """Give each send its own counters while keeping the same bound SDK client."""
        stream = self.model_copy()
        return super(_AnthropicUsage, stream)._astream(*args, **kwargs)

    def _make_message_chunk_from_anthropic_event(
        self, event: Any, **kwargs: Any
    ) -> tuple[AIMessageChunk | None, Any]:
        if event.type == "message_start":
            self._previous = event.message.usage
            self._reported = None
        elif event.type == "message_delta" and self._previous is not None:
            missing = {
                key: getattr(self._previous, key, None)
                for key in (
                    "input_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                )
                if getattr(event.usage, key, None) is None
            }
            if not getattr(event.usage, "cache_creation", None):
                missing["cache_creation"] = _cache_write_lengths(
                    getattr(self._previous, "cache_creation", None),
                    getattr(event.usage, "cache_creation_input_tokens", None),
                )
            self._previous = event.usage.model_copy(update=missing)
            event = event.model_copy(update={"usage": self._previous})

        chunk, block = super()._make_message_chunk_from_anthropic_event(event, **kwargs)
        if chunk is not None and (total := chunk.usage_metadata):
            chunk.usage_metadata = subtract_usage(total, self._reported)
            self._reported = total
        return chunk, block


class LeaseChatAnthropic(LeaseBoundChatModelMixin, _AnthropicUsage):
    """``ChatAnthropic`` whose SDK clients use the lease-owned HTTP clients.

    The installed ``_client``/``_async_client`` properties draw from
    langchain-anthropic's process-wide default client cache; these overrides
    build the SDK clients on the lease-owned clients instead.
    """

    _lease_guard: LeaseSendGuard | None = PrivateAttr(default=None)
    _owned_http: OwnedHttpClients | None = PrivateAttr(default=None)

    def bind_owned_http(self, owned: OwnedHttpClients) -> None:
        if self._owned_http is not None:
            raise LeaseProviderTransportError("anthropic lease clients are already bound")
        self._owned_http = owned

    def lease_async_sdk_client(self) -> anthropic.AsyncClient:
        return self._async_client

    def _require_owned_http(self) -> OwnedHttpClients:
        if self._owned_http is None or self._owned_http.sync_client is None:
            raise LeaseProviderTransportError("anthropic lease clients are not bound")
        return self._owned_http

    @cached_property
    def _client(self) -> anthropic.Client:
        sync_client = self._require_owned_http().sync_client
        return anthropic.Client(**self._client_params, http_client=sync_client)

    @cached_property
    def _async_client(self) -> anthropic.AsyncClient:
        async_client = self._require_owned_http().async_client
        return anthropic.AsyncClient(**self._client_params, http_client=async_client)


def build_openai_family_model(
    kwargs: dict[str, Any],
    *,
    guard: LeaseSendGuard,
    owned: OwnedHttpClients,
    provider: str = "openai",
) -> LeaseChatOpenAI:
    try:
        model = LeaseChatOpenAI(
            **kwargs,
            max_retries=0,
            http_client=owned.sync_client,
            http_async_client=owned.async_client,
        )
    except ValueError as exc:
        if "openai_proxy" not in str(exc):
            raise
        raise LeaseProviderTransportError(
            "an OPENAI_PROXY proxy cannot share the lease-owned transport"
        ) from exc
    _verify_openai_base_url(model, kwargs.get("base_url"))
    root = model.root_async_client
    bound = root._client if root is not None else None  # noqa: SLF001 — verify SDK binding
    if root is None or bound is not owned.async_client or root.max_retries != 0:
        raise LeaseProviderTransportError("openai async client is not the lease-owned client")
    model.bind_lease_guard(guard, provider=provider, client_base_url=str(root.base_url))
    return model


def _without_trailing_slash(url: str | httpx2.URL) -> httpx2.URL:
    """The SDK ends the path of its base URL with a slash, in front of any query."""
    parsed = httpx2.URL(url)
    path, mark, query = parsed.raw_path.partition(b"?")
    return parsed.copy_with(raw_path=(path.rstrip(b"/") or b"/") + mark + query)


def _verify_openai_base_url(model: LeaseChatOpenAI, pinned: str | None) -> None:
    """The factory-pinned base URL must survive into both SDK roots (env cannot win)."""

    if not pinned:
        raise LeaseProviderTransportError("openai-family lease models require a pinned base url")
    expected = _without_trailing_slash(pinned)
    roots = (model.root_client, model.root_async_client)
    if model.openai_api_base != pinned or any(
        root is None or _without_trailing_slash(root.base_url) != expected for root in roots
    ):
        raise LeaseProviderTransportError("openai base url was redirected after construction")


def build_anthropic_model(
    kwargs: dict[str, Any], *, guard: LeaseSendGuard, owned: OwnedHttpClients
) -> LeaseChatAnthropic:
    model = LeaseChatAnthropic(**kwargs, max_retries=0)
    model.bind_lease_guard(guard, provider="anthropic")
    model.bind_owned_http(owned)
    sdk = model.lease_async_sdk_client()
    if model.anthropic_api_url != kwargs.get("base_url"):
        raise LeaseProviderTransportError("anthropic base url was redirected after construction")
    if sdk._client is not owned.async_client or sdk.max_retries != 0:  # noqa: SLF001
        raise LeaseProviderTransportError("anthropic async client is not the lease-owned client")
    return model
