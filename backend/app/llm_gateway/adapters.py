"""Single sends for embeddings, images, moderation and non-billable connection checks."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import Any, Literal
from uuid import UUID

import httpx
from langchain_core.messages import BaseMessage, HumanMessage

from app.config import settings
from app.llm_authz.contract import TOKEN_HEADERS, UPSTREAM, VERDICT
from app.llm_authz.tokens import issue_token
from app.outbound.client import outbound_http_client

from .attempts import Limits
from .contracts import CallSpec, NullLedger, Route, Usage
from .credentials import guard_for_call
from .guard import LOGICAL_CALL, SEND_PASS, GatewayGuard, usage_of
from .ledger import PostgresLedger
from .transports import agentgateway, through_agentgateway

type ProbePurpose = Literal["model_test", "health_check", "list_models", "credential_test"]
_ONCE = Limits(per_route=1, total=1)
_RAW_REPLY_BYTES = 1024 * 1024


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
    spec = CallSpec(purpose, tenant_id or UUID(int=0))
    route = Route(provider, model_name or purpose, "", base_url=base_url)
    guard = guard_for_call(spec, route, limits=_ONCE, ledger=NullLedger())
    return await send_once(guard, attempt, measure=lambda _result: None, input_tokens=0)


async def probe_chat(
    purpose: Literal["model_test", "health_check"],
    *,
    provider: str,
    model_name: str,
    api_key: str | None,
    base_url: str | None,
    tenant_id: UUID | None,
    prompt: str,
) -> BaseMessage:
    from app.agent_runtime.model_factory import create_chat_model_for_test

    model = create_chat_model_for_test(
        provider=provider,
        model_name=model_name,
        api_key=api_key,
        base_url=base_url,
        single_send=True,
    )
    return await probe(
        purpose,
        provider,
        lambda: model.ainvoke([HumanMessage(content=prompt)]),
        tenant_id=tenant_id,
        model_name=model_name,
        base_url=base_url,
    )


async def send_once[T](
    guard: GatewayGuard,
    attempt: Callable[[], Awaitable[T]],
    *,
    measure: Callable[[T], Usage | None],
    input_tokens: int,
    event_id: UUID | None = None,
) -> T:
    """Never inherit an enclosing chat's retry budget or request ID."""
    previous = LOGICAL_CALL.set(None)
    try:
        return await guard.send(
            attempt, measure=measure, input_tokens=input_tokens, run_event_id=event_id
        )
    finally:
        LOGICAL_CALL.reset(previous)


def metered_guard(spec: CallSpec, route: Route) -> GatewayGuard:
    gateway = spec.purpose != "moderation" and through_agentgateway(route)
    target = replace(route, api_key="", transport="agentgateway") if gateway else route
    return guard_for_call(
        spec,
        target,
        ledger=PostgresLedger(limits="observe") if spec.purpose == "memory_search" else None,
        limits=_ONCE,
        issue_token=issue_token if gateway else None,
    )


@asynccontextmanager
async def gateway_response(
    path: Literal["/embeddings", "/chat/completions"],
    body: dict[str, Any],
    *,
    seconds: float,
) -> AsyncIterator[httpx.Response]:
    """A non-SDK send to the trusted local transport uses only its one-time token."""
    async with _raw_gateway_response("openai", path, seconds=seconds, json=body) as response:
        response.raise_for_status()
        yield response


@asynccontextmanager
async def _raw_gateway_response(
    provider: str,
    path: str,
    *,
    seconds: float,
    headers: Mapping[str, str] | None = None,
    json: dict[str, Any] | None = None,
    content: bytes | None = None,
) -> AsyncIterator[httpx.Response]:
    """A provider's reply as it came, refused ones too. agentgateway's own refusal is raised."""
    carried = SEND_PASS.get()
    if carried is None:
        raise agentgateway.MissingAttemptToken(agentgateway.MissingAttemptToken.code)
    name, scheme = TOKEN_HEADERS[provider]
    sent = {**(headers or {}), name: scheme + carried.token, "Accept-Encoding": "identity"}
    if carried.traceparent is not None:
        sent["traceparent"] = carried.traceparent
    base = agentgateway.PREFIXES.get(provider, agentgateway.OPENAI_PREFIX)
    url = settings.llm_agentgateway_url.rstrip("/") + base + path
    async with outbound_http_client(timeout=seconds, environment_proxies=False) as client:
        request = client.build_request("POST", url, json=json, content=content, headers=sent)
        agentgateway.check_body_size(request.content)
        response = await client.send(request, stream=True)
        try:
            if response.status_code >= 400 and UPSTREAM not in response.headers:
                response.headers.setdefault(VERDICT, "unavailable")
                response.raise_for_status()
            yield response
        finally:
            await response.aclose()


@asynccontextmanager
async def _raw_direct_response(
    route: Route, path: str, *, seconds: float, headers: Mapping[str, str], **body: Any
) -> AsyncIterator[httpx.Response]:
    if not route.base_url or not route.api_key.strip():
        raise ValueError("direct_route_incomplete")
    name, scheme = TOKEN_HEADERS.get(route.provider, TOKEN_HEADERS["openai"])
    sent = {**headers, name: scheme + route.api_key}
    async with (
        outbound_http_client(
            https_only=True,
            ssrf_guard=True,
            environment_proxies=False,
            follow_redirects=False,
            timeout=seconds,
        ) as client,
        client.stream("POST", route.base_url + path, headers=sent, **body) as response,
    ):
        yield response


async def raw_chat[T](
    guard: GatewayGuard,
    path: Literal["/chat/completions", "/v1/messages"],
    read: Callable[[httpx.Response], T],
    *,
    headers: Mapping[str, str] | None = None,
    json: dict[str, Any] | None = None,
    content: bytes | None = None,
) -> T:
    """Ask once without an SDK, and return what ``read`` makes of the provider's own reply.

    ``read`` also gets a refused reply, because it may state a charge. The ledger still
    records that send as failed.
    """
    route, seconds = guard.route, guard.seconds
    if seconds is None:
        raise ValueError("raw_send_without_deadline")
    through = route.transport == "agentgateway"
    trusted = (b"x-moldy-" if through else b"x-litellm-", b"x-request-id")
    refused: list[T] = []

    async def attempt() -> T:
        body = {"json": json, "content": content}
        opened = (
            _raw_gateway_response(route.provider, path, seconds=seconds, headers=headers, **body)
            if through
            else _raw_direct_response(route, path, seconds=seconds, headers=headers or {}, **body)
        )
        started = monotonic()
        async with opened as response:
            payload = bytearray()
            async for chunk in response.aiter_bytes():
                if len(payload) + len(chunk) > _RAW_REPLY_BYTES:
                    raise ValueError("raw_reply_too_large")
                payload.extend(chunk)
        reply = httpx.Response(
            response.status_code,
            headers=[
                (name, value)
                for name, value in response.headers.raw
                if name.lower().startswith(trusted)
            ],
            content=bytes(payload),
            request=response.request,
        )
        reply.elapsed = timedelta(seconds=monotonic() - started)
        result = read(reply)
        if not reply.is_success:
            refused.append(result)
            reply.raise_for_status()
        return result

    try:
        return await guard.send(attempt, measure=usage_of)
    except httpx.HTTPStatusError:
        if not refused:
            raise
        return refused[0]


def reported_usage(payload: Mapping[str, Any]) -> Usage | None:
    if not isinstance(payload, Mapping):
        return None
    usage = payload.get("usage")
    if not isinstance(usage, Mapping):
        return None
    incoming = usage.get("prompt_tokens", usage.get("input_tokens", usage.get("total_tokens")))
    outgoing = usage.get("completion_tokens", usage.get("output_tokens", 0))
    if not all(type(n) is int and 0 <= n < 2**31 for n in (incoming, outgoing)):
        return None
    amount = None
    if usage.get("cost") is not None:
        try:
            value = Decimal(str(usage["cost"]))
            if value.is_finite() and 0 <= value < 10**10:
                amount = value
        except InvalidOperation:
            pass
    return Usage(
        int(incoming),
        int(outgoing),
        provider_cost=amount,
        response_model=str(payload["model"])[:200] if payload.get("model") else None,
    )


async def embedding(
    spec: CallSpec,
    route: Route,
    body: dict[str, Any],
    *,
    seconds: float,
) -> dict[str, Any]:
    guard = metered_guard(spec, route)

    async def attempt() -> dict[str, Any]:
        if guard.route.transport == "direct":
            if not route.base_url:
                raise ValueError("embedding_base_url_required")
            headers = {"Authorization": f"Bearer {route.api_key}"} if route.api_key else {}
            async with outbound_http_client(
                timeout=seconds, https_only=bool(route.api_key)
            ) as client:
                response = await client.post(
                    f"{route.base_url.rstrip('/')}/embeddings", json=body, headers=headers
                )
                response.raise_for_status()
                return response.json()
        async with gateway_response("/embeddings", body, seconds=seconds) as response:
            await response.aread()
            return response.json()

    estimated = sum((len(text) + 1) // 2 for text in body["input"])
    return await send_once(guard, attempt, measure=reported_usage, input_tokens=estimated)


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


async def list_provider_models(
    provider: str,
    tenant_id: UUID | None,
    url: str,
    headers: dict[str, str],
) -> httpx.Response:
    """Model discovery is one direct, non-billable read, including custom API roots."""
    async with outbound_http_client(timeout=15.0, https_only=bool(headers)) as client:
        return await probe_http(
            "list_models",
            provider,
            client,
            request={"method": "GET", "url": url, "headers": headers},
            tenant_id=tenant_id,
        )
