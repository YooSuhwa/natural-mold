"""Send through agentgateway, which holds the key. Each send carries a token of its own."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.agent_runtime.lease_model_factory import (
    LeaseModelSpec,
    LeaseOwnedModel,
    create_lease_chat_model,
)

from ..guard import ATTEMPT_TOKEN, GatewayGuard

PREFIXES = {"anthropic": "/anthropic", "google": "/google"}
OPENAI_PREFIX = "/openai/v1"
HEADERS = {"anthropic": ("x-api-key", ""), "google": ("x-goog-api-key", "")}


class MissingAttemptToken(RuntimeError):
    code = "llm_attempt_token_missing"


def chat_model(guard: GatewayGuard, gateway_url: str, **params: Any) -> LeaseOwnedModel:
    if guard.issue_token is None:
        raise MissingAttemptToken(MissingAttemptToken.code)
    route = replace(guard.route, transport="agentgateway")
    spec = LeaseModelSpec(
        route.provider,
        route.model_name,
        api_key="held-by-the-gateway",
        base_url=gateway_url.rstrip("/") + PREFIXES.get(route.provider, OPENAI_PREFIX),
        params=params,
    )
    owned = create_lease_chat_model(spec, guard=replace(guard, route=route))
    name, prefix = HEADERS.get(route.provider, ("authorization", "Bearer "))

    async def carry_token(request: Any) -> None:
        token = ATTEMPT_TOKEN.get()
        if token is None:
            raise MissingAttemptToken(MissingAttemptToken.code)
        request.headers[name] = prefix + token

    cleanup = owned._cleanup  # noqa: SLF001 - the factory's own HTTP client
    client = getattr(cleanup, "async_client", None) or cleanup.async_http
    client.event_hooks["request"].append(carry_token)
    return owned
