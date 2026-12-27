"""Shared chat-model and moderation client caches, cache keys, client cleanup and SSL context."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import weakref
from collections import OrderedDict
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from langchain_core.language_models import BaseChatModel

from app.http_ssl import get_outbound_ssl_context

if TYPE_CHECKING:
    import httpx
    from openai import AsyncOpenAI, OpenAI

_MODEL_CACHE_MAXSIZE = 64
_MODEL_CACHE: OrderedDict[tuple[Any, ...], BaseChatModel] = OrderedDict()
_MODERATION_CLIENTS: OrderedDict[tuple[str | None, str, int], tuple[OpenAI, AsyncOpenAI]] = (
    OrderedDict()
)


def _api_key_fingerprint(api_key: str | None) -> str | None:
    if not api_key:
        return None
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(k): _jsonable(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _model_cache_key(
    *,
    provider: str,
    model_name: str,
    resolved_key: str | None,
    base_url: str | None,
    kwargs: dict[str, Any],
    context_window: int | None = None,
) -> tuple[Any, ...]:
    key_kwargs = {
        k: v for k, v in kwargs.items() if k not in {"api_key", "http_async_client", "http_client"}
    }
    return (
        provider,
        model_name,
        base_url,
        _api_key_fingerprint(resolved_key),
        context_window,
        json.dumps(_jsonable(key_kwargs), sort_keys=True, separators=(",", ":")),
    )


def _aclose_on(loop: asyncio.AbstractEventLoop, http: httpx.AsyncClient) -> None:
    """Close a dropped async pool on the loop its connections belong to, from any thread.

    The finalizer of the SDK client that used the pool calls it wherever the collector runs:
    on another thread, inside another loop or outside any. Once that loop has closed there is
    nothing to close the pool on; its sockets go with their transports.
    """
    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(lambda: loop.create_task(http.aclose()))


def close_when_unused(
    sync_sdk: object, sync_http: httpx.Client, async_sdk: object, async_http: httpx.AsyncClient
) -> None:
    """Close each pool once the SDK client that uses it is collected.

    A run keeps its model for the whole turn, so the caches only drop one. The SDK client is
    watched and not the model, because ``model_copy`` shares the SDK client between models.
    """
    weakref.finalize(sync_sdk, sync_http.close).atexit = False
    with contextlib.suppress(RuntimeError):
        loop = asyncio.get_running_loop()
        weakref.finalize(async_sdk, _aclose_on, loop, async_http).atexit = False


def moderation_clients(api_key: str, base_url: str) -> tuple[OpenAI, AsyncOpenAI]:
    """The ``openai_moderation`` clients for one key and endpoint, kept like cached models.

    Reused across runs and bounded by ``_MODEL_CACHE_MAXSIZE``. A run keeps the pair it was
    given for its whole turn, so eviction and ``clear_model_cache`` only drop a pair, and each
    pool is closed once its SDK client is collected: httpx does not close a client's
    connection pool when it is garbage collected, so a pair built per run stayed open.
    """
    from openai import DEFAULT_MAX_RETRIES, AsyncOpenAI, OpenAI

    from app.llm_gateway.credentials import gateway_enabled
    from app.outbound.client import outbound_http_client, outbound_sync_http_client

    retries = 0 if gateway_enabled("moderation") else DEFAULT_MAX_RETRIES
    slot = (_api_key_fingerprint(api_key), base_url, retries)
    cached = _MODERATION_CLIENTS.get(slot)
    if cached is not None:
        _MODERATION_CLIENTS.move_to_end(slot)
        return cached

    sync_http = outbound_sync_http_client(timeout=5.0)
    async_http = outbound_http_client(timeout=5.0)
    clients = (
        OpenAI(api_key=api_key, base_url=base_url, http_client=sync_http, max_retries=retries),
        AsyncOpenAI(
            api_key=api_key, base_url=base_url, http_client=async_http, max_retries=retries
        ),
    )
    close_when_unused(clients[0], sync_http, clients[1], async_http)
    _MODERATION_CLIENTS[slot] = clients
    while len(_MODERATION_CLIENTS) > _MODEL_CACHE_MAXSIZE:
        _MODERATION_CLIENTS.popitem(last=False)
    return clients


def clear_model_cache() -> None:
    """Drop the cached models and moderation clients; a run may still use one of them.

    Their connections close when nothing uses them any more (``close_when_unused``).
    """

    _MODEL_CACHE.clear()
    _MODERATION_CLIENTS.clear()


_ssl_ctx = get_outbound_ssl_context()
