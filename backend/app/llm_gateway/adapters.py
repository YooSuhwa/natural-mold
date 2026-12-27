"""Single sends for embeddings, images, moderation and non-billable connection checks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal
from uuid import UUID

import httpx

from .attempts import Limits
from .contracts import CallSpec, NullLedger, Route, Usage
from .credentials import gateway_enabled, guard_for_call
from .guard import LOGICAL_CALL, GatewayGuard

type ProbePurpose = Literal["model_test", "health_check", "list_models", "credential_test"]
_ONCE = Limits(per_route=1, total=1)


async def probe[T](
    purpose: ProbePurpose,
    provider: str,
    attempt: Callable[[], Awaitable[T]],
    *,
    tenant_id: UUID | None = None,
    model_name: str = "",
    base_url: str | None = None,
) -> T:
    """A platform probe has no tenant. It never issues a token or accesses the ledger."""
    if not gateway_enabled(purpose):
        return await attempt()
    spec = CallSpec(purpose, tenant_id or UUID(int=0))
    route = Route(provider, model_name or purpose, "", base_url=base_url)
    guard = guard_for_call(spec, route, limits=_ONCE, ledger=NullLedger())
    return await send_once(guard, attempt, measure=lambda _result: None, input_tokens=0)


async def send_once[T](
    guard: GatewayGuard,
    attempt: Callable[[], Awaitable[T]],
    *,
    measure: Callable[[T], Usage | None],
    input_tokens: int,
) -> T:
    """Never inherit an enclosing chat's retry budget or request ID."""
    previous = LOGICAL_CALL.set(None)
    try:
        return await guard.send(attempt, measure=measure, input_tokens=input_tokens)
    finally:
        LOGICAL_CALL.reset(previous)


async def probe_http(
    purpose: ProbePurpose,
    provider: str,
    client: httpx.AsyncClient,
    *,
    request: dict[str, Any],
    tenant_id: UUID | None = None,
    model_name: str = "",
) -> httpx.Response:
    async def attempt() -> httpx.Response:
        response = await client.request(**request)
        if purpose != "credential_test":
            response.raise_for_status()
        return response

    return await probe(
        purpose,
        provider,
        attempt,
        tenant_id=tenant_id,
        model_name=model_name,
        base_url=httpx.URL(request["url"]).host,
    )
