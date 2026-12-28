"""Send through agentgateway, which holds the key. Each send carries a token of its own."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.agent_runtime.lease_model_factory import (
    LeaseModelSpec,
    LeaseOwnedModel,
    create_lease_chat_model,
)
from app.llm_authz.contract import (
    REASON,
    TOKEN_HEADERS,
    UNAVAILABLE,
    UPSTREAM,
    VERDICT,
    official,
)

from ..errors import BodyTooLarge
from ..guard import SEND_PASS, GatewayGuard

PREFIXES = {"anthropic": "/anthropic", "google": "/google"}
OPENAI_PREFIX = "/openai/v1"
MAX_BODY_BYTES = 64 * 1024 * 1024


def check_body_size(body: bytes) -> None:
    if len(body) > MAX_BODY_BYTES:
        raise BodyTooLarge()


async def mark_gateway_failure(response: Any) -> None:
    """Mark what agentgateway answered before it asked a provider: ``x-moldy-upstream`` is missing.

    These are its words when the authorization server is down, late or broken.
    """
    headers = response.headers
    if response.status_code < 400 or UPSTREAM in headers or VERDICT in headers:
        return
    headers[VERDICT] = "unavailable"
    if await response.aread() == b"authorization failed":
        headers[REASON] = UNAVAILABLE


class MissingAttemptToken(RuntimeError):
    code = "llm_attempt_token_missing"


class UnsupportedAddress(RuntimeError):
    code = "llm_agentgateway_address_unsupported"


def chat_model(guard: GatewayGuard, gateway_url: str, **params: Any) -> LeaseOwnedModel:
    if guard.issue_token is None:
        raise MissingAttemptToken(MissingAttemptToken.code)
    if not official(guard.route.provider, guard.route.base_url):
        raise UnsupportedAddress(UnsupportedAddress.code)
    route = replace(guard.route, api_key="", transport="agentgateway")
    spec = LeaseModelSpec(
        route.provider,
        route.model_name,
        api_key="held-by-the-gateway",
        base_url=gateway_url.rstrip("/") + PREFIXES.get(route.provider, OPENAI_PREFIX),
        params=params,
    )
    owned = create_lease_chat_model(spec, guard=replace(guard, route=route))
    name, prefix = TOKEN_HEADERS[route.provider]

    async def carry_token(request: Any) -> None:
        check_body_size(await request.aread())
        carried = SEND_PASS.get()
        if carried is None:
            raise MissingAttemptToken(MissingAttemptToken.code)
        request.headers[name] = prefix + carried.token
        if carried.traceparent is not None:
            request.headers["traceparent"] = carried.traceparent

    cleanup = owned._cleanup  # noqa: SLF001 - the factory's own HTTP client
    client = getattr(cleanup, "async_client", None) or cleanup.async_http
    client.event_hooks["request"].append(carry_token)
    client.event_hooks["response"].append(mark_gateway_failure)
    return owned
