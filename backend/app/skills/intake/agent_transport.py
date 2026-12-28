from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal, DecimalException

import httpx
from langchain_core.messages import AIMessage, BaseMessage

from app.exceptions import AppError
from app.execution_digest import canonical_bytes
from app.llm_gateway.adapters import raw_gateway_response
from app.llm_gateway.guard import GatewayGuard, usage_of
from app.outbound.client import outbound_http_client
from app.services.skill_evaluation_usage import ModelPricing

from . import evaluation_gateway
from .agent_messages import finish_reason, request_body, response_message
from .agent_request_limits import input_token_budget
from .evaluation_routes import LIMITS, call_ceiling
from .evaluation_send import DIRECT

_INVALID = (ValueError, KeyError, TypeError, AttributeError, RecursionError, DecimalException)
_RESPONSE_BYTES = 1024 * 1024


class PreparationError(ValueError):
    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


@dataclass(frozen=True, slots=True)
class PaidReply:
    message: AIMessage | None = field(repr=False, default=None)
    usage_metadata: dict[str, int] | None = None
    cost_usd: Decimal | None = None
    duration_ms: int = 0
    receipt_ref: str | None = None
    reason_code: str | None = None
    finish_reason: str | None = field(repr=False, default=None)
    tokens_cached: int | None = None
    not_sent: str | None = None


def _path(provider: str) -> str:
    return "/v1/messages" if provider == "anthropic" else "/chat/completions"


def _endpoint(route: dict) -> str:
    provider, url = route["provider"], route["base_url"]
    if provider == "openai_compatible":
        if evaluation_gateway.endpoint(url) != url:
            raise PreparationError("evaluation_changed")
    elif provider not in DIRECT or DIRECT[provider] != url:
        raise PreparationError("evaluation_changed")
    return url + _path(provider)


def _check_ceiling(route: dict) -> None:
    try:
        required = call_ceiling(route["provider"], route["purpose"], ModelPricing.from_route(route))
        if Decimal(route["unit_usd"]) != required:
            raise ValueError
    except (*_INVALID, AppError):
        raise PreparationError("evaluation_changed") from None


def _evidence(response: httpx.Response, data: dict, route: dict) -> PaidReply:
    provider = route["provider"]
    usage = data["usage"]
    if provider == "openai_compatible":
        receipt = evaluation_gateway.read_receipt(response)
        return PaidReply(
            usage_metadata=receipt.usage_metadata,
            cost_usd=receipt.charged,
            receipt_ref=receipt.reference(route["base_url"]),
        )
    tokens_cached = None
    if provider == "anthropic":
        incoming, outgoing = usage["input_tokens"], usage["output_tokens"]
        if (
            usage.get("cache_read_input_tokens")
            or usage.get("cache_creation_input_tokens")
            or any((usage.get("cache_creation") or {}).values())
            or any((usage.get("server_tool_use") or {}).values())
            or usage.get("service_tier") not in (None, "standard")
        ):
            raise ValueError("provider_unknown")
    else:
        incoming, outgoing = usage["prompt_tokens"], usage["completion_tokens"]
        details = usage.get("prompt_tokens_details")
        if details is None:
            details = {}
        if not isinstance(details, dict):
            raise ValueError("provider_unknown")
        tokens_cached = details.get("cached_tokens")
        if "cached_tokens" in details and type(tokens_cached) is not int:
            raise ValueError("provider_unknown")
        if (
            details.get("cache_write_tokens")
            or any((details.get("cache_write_tokens_details") or {}).values())
            or details.get("audio_tokens")
            or details.get("image_tokens")
            or (usage.get("completion_tokens_details") or {}).get("audio_tokens")
            or data.get("service_tier") not in (None, "default")
        ):
            raise ValueError("provider_unknown")
    if any(type(n) is not int or not 0 <= n <= 2147483647 for n in (incoming, outgoing)):
        raise ValueError("provider_unknown")
    return PaidReply(
        usage_metadata={"input_tokens": incoming, "output_tokens": outgoing},
        cost_usd=ModelPricing.from_route(route).cost_for(
            incoming, outgoing, tokens_cached=tokens_cached
        ),
        tokens_cached=tokens_cached,
    )


def _unique_fields(pairs: list[tuple[str, object]]) -> object:
    obj = dict(pairs)
    return obj if len(obj) == len(pairs) else object()


def _refused(body: dict, reason: str | None) -> bool:
    if reason in ("content_filter", "refusal"):
        return True
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return False
    message = choices[0].get("message")
    return isinstance(message, dict) and bool(message.get("refusal"))


def _rerouted(headers: httpx.Headers, route: dict) -> bool:
    if route["provider"] != "openai_compatible":
        return False
    return (
        headers.get("x-litellm-attempted-fallbacks", "0") != "0"
        or headers.get("x-litellm-attempted-retries", "0") != "0"
        or headers.get("x-litellm-model-group", route["model_name"]) != route["model_name"]
        or "x-litellm-cache-key" in headers
        or headers.get("x-litellm-cache-hit", "false").lower() == "true"
    )


def _reply(response: httpx.Response, route: dict, input_limit: int, output_limit: int) -> PaidReply:
    anthropic = route["provider"] == "anthropic"
    blocked = response.status_code in (400, 401, 402, 403, 404, 422, 429) or _rerouted(
        response.headers, route
    )
    try:
        data = response.json(object_pairs_hook=_unique_fields)
        reason = finish_reason(data, anthropic=anthropic)
        blocked = blocked or _refused(data, reason)
        if not isinstance(data["usage"], dict):
            raise ValueError("provider_unknown")
        reply = replace(_evidence(response, data, route), finish_reason=reason)
    except (*_INVALID, AppError):
        return PaidReply(reason_code="provider_blocked" if blocked else "provider_unknown")
    counts = reply.usage_metadata
    if reply.cost_usd is None or not counts:
        return replace(reply, reason_code="provider_unknown")
    if (
        reply.cost_usd > Decimal(route["unit_usd"])
        or counts["input_tokens"] > input_limit
        or counts["output_tokens"] > output_limit
    ):
        return replace(reply, reason_code="provider_over_limit")
    if blocked:
        return replace(reply, reason_code="provider_blocked")
    if not response.is_success:
        return replace(reply, reason_code="provider_unknown")
    if not reason:
        return replace(reply, reason_code="invalid_tool_call")
    try:
        message = response_message(
            data, anthropic=anthropic, reason=reason, grade=route["purpose"] == "grade"
        )
    except _INVALID:
        return replace(reply, reason_code="invalid_tool_call")
    return replace(reply, message=message)


@asynccontextmanager
async def _direct(
    url: str, headers: dict[str, str], body: bytes, seconds: float
) -> AsyncIterator[httpx.Response]:
    async with (
        outbound_http_client(
            https_only=True,
            ssrf_guard=True,
            environment_proxies=False,
            follow_redirects=False,
            timeout=seconds,
        ) as client,
        client.stream("POST", url, headers=headers, content=body) as response,
    ):
        yield response


async def _received(
    opened: AbstractAsyncContextManager[httpx.Response], headers: tuple[bytes, ...]
) -> httpx.Response:
    """Read a bounded reply, with only the headers its sender may be believed about."""
    async with opened as response:
        payload = bytearray()
        async for chunk in response.aiter_bytes():
            if len(payload) + len(chunk) > _RESPONSE_BYTES:
                raise ValueError("provider_unknown")
            payload.extend(chunk)
    return httpx.Response(
        response.status_code,
        headers=[
            (name, value)
            for name, value in response.headers.raw
            if name.lower().startswith(headers)
        ],
        content=bytes(payload),
        request=response.request,
    )


@dataclass(frozen=True, slots=True)
class PreparedCall:
    _route: bytes = field(repr=False)
    body: bytes = field(repr=False)
    input_limit: int
    output_limit: int
    _sent: asyncio.Event = field(repr=False, default_factory=asyncio.Event, init=False)

    @property
    def route(self) -> dict:
        return json.loads(self._route)

    def _open(
        self, api_key: str | None, seconds: float
    ) -> AbstractAsyncContextManager[httpx.Response]:
        """The one request of this call. Without a key, agentgateway sends it with its own."""
        if self._sent.is_set():
            raise PreparationError("already_sent")
        self._sent.set()
        if (
            (api_key is not None and not api_key.strip())
            or not math.isfinite(seconds)
            or seconds <= 0
        ):
            raise PreparationError("evaluation_changed")
        route = self.route
        provider, url = route["provider"], _endpoint(route)
        _check_ceiling(route)
        headers = {"Content-Type": "application/json"}
        if provider == "anthropic":
            headers["anthropic-version"] = "2023-06-01"
        if api_key is None:
            return raw_gateway_response(
                provider, _path(provider), seconds=seconds, headers=headers, content=self.body
            )
        if provider == "anthropic":
            headers["x-api-key"] = api_key
        else:
            headers["Authorization"] = "Bearer " + api_key
        if provider == "openai_compatible":
            headers["Cache-Control"] = "no-cache, no-store"
        return _direct(url, headers, self.body, seconds)

    async def send(self, *, api_key: str, timeout_seconds: float) -> PaidReply:
        opened = self._open(api_key, timeout_seconds)
        started = time.monotonic_ns()
        try:
            async with asyncio.timeout(timeout_seconds):
                raw = await _received(opened, (b"x-litellm-",))
            reply = _reply(raw, self.route, self.input_limit, self.output_limit)
        except (OSError, ValueError, httpx.HTTPError):
            reply = PaidReply(reason_code="provider_unknown")
        return replace(reply, duration_ms=(time.monotonic_ns() - started) // 1_000_000)

    async def send_with(
        self, guard: GatewayGuard, *, api_key: str, timeout_seconds: float
    ) -> PaidReply:
        """Refused replies may still state a charge. Anything that broke is raised instead."""
        through = guard.route.transport == "agentgateway"
        opened = self._open(None if through else api_key, timeout_seconds)
        headers = (b"x-moldy-" if through else b"x-litellm-", b"x-request-id")
        refused: PaidReply | None = None

        async def attempt() -> PaidReply:
            nonlocal refused
            started = time.monotonic_ns()
            raw = await _received(opened, headers)
            reply = replace(
                _reply(raw, self.route, self.input_limit, self.output_limit),
                duration_ms=(time.monotonic_ns() - started) // 1_000_000,
            )
            if not raw.is_success:
                refused = reply
                raw.raise_for_status()
            return reply

        try:
            return await guard.send(attempt, measure=usage_of)
        except httpx.HTTPStatusError:
            if refused is None:
                raise
            return refused


def prepare_call(
    *,
    route: dict,
    messages: Sequence[BaseMessage],
    tools: Sequence[dict],
    input_limit: int,
    output_limit: int,
) -> PreparedCall:
    try:
        _endpoint(route)
        purpose = route["purpose"]
        max_input, max_output = LIMITS[purpose]
        limits = (input_limit, output_limit, route["input_limit"], route["output_limit"])
        if (
            route["transport"] != "direct"
            or not isinstance(route["model_name"], str)
            or not route["model_name"].strip()
            or any(type(n) is not int or n < 1 for n in limits)
        ):
            raise ValueError
        incoming = min(input_limit, route["input_limit"], max_input)
        outgoing = min(output_limit, route["output_limit"], max_output)
        saved = canonical_bytes(route)
    except (*_INVALID, AppError):
        raise PreparationError("evaluation_changed") from None
    _check_ceiling(route)
    if purpose == "grade" and (tools or len(messages) != 2):
        raise PreparationError("invalid_tool_call")
    try:
        body = request_body(route["provider"], route["model_name"], messages, tools, outgoing)
    except _INVALID:
        raise PreparationError("invalid_tool_call") from None
    if len(body) > incoming:
        raise PreparationError("context_limit")
    try:
        tokens = input_token_budget(route["provider"], route["model_name"], body, outgoing)
    except _INVALID:
        raise PreparationError("invalid_tool_call") from None
    reserved_bytes = len(body) + 256 + 32 * len(messages) + 64 * len(tools)
    if max(tokens, reserved_bytes) > incoming:
        raise PreparationError("context_limit")
    return PreparedCall(saved, body, incoming, outgoing)
