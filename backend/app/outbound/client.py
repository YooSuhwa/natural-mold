"""``outbound_http_client()`` — the one way to build an outbound httpx client (11.9).

Always the shared trust store (``http_ssl.get_outbound_ssl_context``; OS store plus the
in-house CA bundle), an explicit timeout and the guarded transport. Never
``verify=False``: ``tests/authz/test_f11_migration_and_ratchet.py`` pins direct
construction.

Environment proxies (``HTTP(S)_PROXY``/``ALL_PROXY``/``NO_PROXY``) are honoured the way
httpx does it (``get_environment_proxies``); because an explicit transport disables
httpx's own lookup, the same mounts are rebuilt here for both the async and the sync
client. Proxied routes keep the destination/https checks but skip IP pinning (the proxy
resolves the name); ``NO_PROXY`` hosts go direct and are pinned.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, cast

import httpcore
import httpx
import httpx2
from httpx._utils import get_environment_proxies

from app.http_ssl import get_outbound_ssl_context
from app.outbound.destination import OutboundBlockedError
from app.outbound.transport import GuardTransport, PinnedBackend, Resolver, pin

DEFAULT_TIMEOUT = 30.0


async def _same_host_redirects_only(response: httpx.Response) -> None:
    if not response.is_redirect:
        return
    location = response.headers.get("location")
    if location is None:
        return
    target = response.request.url.join(location)
    if (target.host, target.port) != (response.request.url.host, response.request.url.port):
        raise OutboundBlockedError(f"redirect to another host '{target.host}' blocked")


def _proxy_mounts[T](build: Callable[[str], T]) -> dict[str, T | None]:
    return {
        pattern: (build(proxy) if proxy else None)
        for pattern, proxy in get_environment_proxies().items()
    }


def outbound_http_client(
    *,
    timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
    https_only: bool = False,
    ssrf_guard: bool = False,
    follow_redirects: bool = False,
    same_host_redirects: bool = False,
    environment_proxies: bool = True,
    headers: dict[str, str] | None = None,
    auth: httpx.Auth | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
    network_backend: httpcore.AsyncNetworkBackend | None = None,
) -> httpx.AsyncClient:
    """Build an ``httpx.AsyncClient``.

    ``https_only`` — credentialed calls (``CREDENTIAL_HTTP_ALLOWED_HOSTS`` excepted).
    ``ssrf_guard`` — public addresses only, TCP pinned to the checked address.
    ``same_host_redirects`` — a redirect to another host raises instead of following.
    Test seams: ``transport`` replaces the wire (no proxies, no pinning; the guard still
    runs); ``network_backend``/``resolver`` replace sockets/DNS under the real pool.
    """

    ctx = get_outbound_ssl_context()
    mounts: dict[str, Any] = {}
    if transport is None:
        direct = httpx.AsyncHTTPTransport(verify=ctx)
        if ssrf_guard:
            pin(direct, PinnedBackend(network_backend, resolver))
        elif network_backend is not None:
            pin(direct, network_backend)
        transport = direct
        if environment_proxies:
            mounts = _proxy_mounts(
                lambda proxy: GuardTransport(
                    httpx.AsyncHTTPTransport(verify=ctx, proxy=proxy),
                    https_only=https_only,
                    literal_check=ssrf_guard,
                )
            )
    hooks: dict[str, list[Any]] = {}
    if same_host_redirects:
        hooks["response"] = [_same_host_redirects_only]
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=follow_redirects,
        headers=headers,
        auth=auth,
        event_hooks=hooks,
        transport=GuardTransport(transport, https_only=https_only),
        mounts=mounts,
    )


def outbound_model_http_clients(*, timeout: float) -> tuple[httpx2.Client, httpx2.AsyncClient]:
    """The sync and async pair for the OpenAI SDK, which is built on ``httpx2`` since 3.0.

    Same trust store, proxies and destination guard as ``outbound_http_client``.
    """

    ctx = get_outbound_ssl_context()

    def guarded(proxy: str | None = None) -> httpx2.AsyncBaseTransport:
        inner = cast(Any, httpx2.AsyncHTTPTransport(verify=ctx, proxy=proxy))
        return cast(Any, GuardTransport(inner))

    return (
        httpx2.Client(
            timeout=timeout,
            transport=httpx2.HTTPTransport(verify=ctx),
            mounts=_proxy_mounts(lambda proxy: httpx2.HTTPTransport(verify=ctx, proxy=proxy)),
        ),
        httpx2.AsyncClient(timeout=timeout, transport=guarded(), mounts=_proxy_mounts(guarded)),
    )


def local_docker_image_available(image: str) -> bool:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}@sha256:[a-f0-9]{64}", image):
        return False
    transport = httpx.HTTPTransport(
        uds="/var/run/docker.sock", trust_env=False, verify=get_outbound_ssl_context()
    )
    url = f"http://localhost/images/{image}/json"
    try:
        with (
            httpx.Client(transport=transport, trust_env=False, timeout=5.0) as client,
            client.stream("GET", url) as response,
        ):
            return response.status_code == 200
    except httpx.HTTPError:
        return False


__all__ = [
    "DEFAULT_TIMEOUT",
    "local_docker_image_available",
    "outbound_http_client",
    "outbound_model_http_clients",
]
