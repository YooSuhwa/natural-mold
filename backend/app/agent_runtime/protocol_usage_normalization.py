"""Single protocol-message and provider-usage normalization contract."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Self, TypedDict

from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.llm_gateway.contracts import ONE_HOUR_WRITE

MAX_STORED_TOKENS = (1 << 31) - 1


class UsageCandidate(TypedDict):
    prompt_tokens: int
    completion_tokens: int
    cache_creation_tokens: int
    cache_read_tokens: int
    assistant_msg_id: str | None
    estimated_cost: float | None


def accounting_counts(sample: UsageCandidate) -> tuple[int, int, int]:
    return (
        sample["prompt_tokens"] + sample["completion_tokens"],
        sample["cache_creation_tokens"],
        sample["cache_read_tokens"],
    )


def storable_cost(cost: float | None) -> float | None:
    return cost if cost is not None and 0 <= cost < 9_999.9999995 else None


def merge_usage_candidate(
    prior: UsageCandidate | None,
    current: UsageCandidate,
) -> UsageCandidate:
    """Merge cumulative provider snapshots without double-counting replayed values."""
    if prior is None:
        return current
    prompt = max(prior["prompt_tokens"], current["prompt_tokens"])
    completion = max(prior["completion_tokens"], current["completion_tokens"])
    complete_costs = (
        sample["estimated_cost"]
        for sample in (prior, current)
        if sample["prompt_tokens"] == prompt
        and sample["completion_tokens"] == completion
        and sample["estimated_cost"] is not None
    )
    return {
        "assistant_msg_id": current["assistant_msg_id"],
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cache_creation_tokens": max(
            prior["cache_creation_tokens"], current["cache_creation_tokens"]
        ),
        "cache_read_tokens": max(prior["cache_read_tokens"], current["cache_read_tokens"]),
        "estimated_cost": max(complete_costs, default=None),
    }


def protocol_message_mappings(
    event: StoredProtocolEvent, *, bounded_usage: bool = False
) -> list[Mapping[str, Any]]:
    """Return normalized message-like mappings from stored protocol shapes."""
    if event["method"] == "custom" and isinstance(event["data"], Mapping):
        if event["data"].get("name") != "usage":
            return []
        payload = event["data"].get("payload")
        return [payload] if isinstance(payload, Mapping) else []
    if event["method"] not in {"messages", "values"}:
        return []
    return _nested_message_mappings(event["data"], bounded_usage=bounded_usage)


def usage_candidate_from_event(
    event: StoredProtocolEvent,
    *,
    cost_per_input_token: float | None,
    cost_per_output_token: float | None,
    bounded_usage: bool = False,
) -> UsageCandidate | None:
    """Return the latest usable provider snapshot from a messages/values event."""
    if event["method"] not in {"messages", "values"}:
        return None
    for message in reversed(protocol_message_mappings(event, bounded_usage=bounded_usage)):
        candidate = usage_candidate_from_mapping(
            message,
            cost_per_input_token=cost_per_input_token,
            cost_per_output_token=cost_per_output_token,
            bounded_usage=bounded_usage,
        )
        if candidate is not None:
            return candidate
    return None


def usage_candidate_from_mapping(
    message: Mapping[str, Any],
    *,
    cost_per_input_token: float | None = None,
    cost_per_output_token: float | None = None,
    bounded_usage: bool = False,
) -> UsageCandidate | None:
    usage = usage_mapping(message)
    if usage is None:
        return None
    prompt_tokens = _nonnegative_int(
        usage,
        "input_tokens",
        "prompt_tokens",
        "tokens_in",
        "total_input_tokens",
        strict=bounded_usage,
    )
    completion_tokens = _nonnegative_int(
        usage,
        "output_tokens",
        "completion_tokens",
        "tokens_out",
        "total_output_tokens",
        strict=bounded_usage,
    )
    if prompt_tokens is None or completion_tokens is None:
        return None
    input_details = _mapping_value(usage.get("input_token_details"))
    prompt_details = _mapping_value(usage.get("prompt_tokens_details"))
    cache_creation_tokens = _nonnegative_int_from_mappings(
        (input_details, usage),
        "cache_creation",
        "cache_creation_tokens",
        strict=bounded_usage,
    )
    cache_creation_tokens = cache_creation_tokens or cache_writes(usage)[0]
    cache_read_tokens = _nonnegative_int_from_mappings(
        (input_details, prompt_details, usage),
        "cache_read",
        "cache_read_tokens",
        "cached_tokens",
        strict=bounded_usage,
    )
    if (
        prompt_tokens == 0
        and completion_tokens == 0
        and cache_creation_tokens == 0
        and cache_read_tokens == 0
    ):
        return None
    if bounded_usage and (
        max(prompt_tokens + completion_tokens, cache_creation_tokens, cache_read_tokens)
        > MAX_STORED_TOKENS
    ):
        return None
    cost = estimated_usage_cost(
        usage,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cache_creation_tokens=cache_creation_tokens,
        cache_read_tokens=cache_read_tokens,
        cost_per_input_token=cost_per_input_token,
        cost_per_output_token=cost_per_output_token,
        bounded_usage=bounded_usage,
    )
    return {
        "assistant_msg_id": text_value(message.get("id") or message.get("assistant_msg_id")),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cache_creation_tokens": cache_creation_tokens,
        "cache_read_tokens": cache_read_tokens,
        "estimated_cost": storable_cost(cost) if bounded_usage else cost,
    }


def usage_mapping(message: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The usage of a message with the gateway's price, which a stream keeps beside it."""
    usage = _reported_usage(message)
    if usage is None or usage.get("moldy_cost_usd_e8") is not None:
        return usage
    for name in ("response_metadata", "metadata"):
        cost = _mapping_value(message.get(name)).get("moldy_cost_usd_e8")
        if cost is not None:
            return {**usage, "moldy_cost_usd_e8": cost}
    return usage


def _reported_usage(message: Mapping[str, Any]) -> Mapping[str, Any] | None:
    metadata = message.get("usage_metadata")
    if isinstance(metadata, Mapping):
        return metadata
    usage = message.get("usage")
    if isinstance(usage, Mapping):
        return usage
    response_metadata = message.get("response_metadata")
    if isinstance(response_metadata, Mapping):
        token_usage = response_metadata.get("token_usage")
        if isinstance(token_usage, Mapping):
            return token_usage
    if all(key in message for key in ("prompt_tokens", "completion_tokens")):
        return message
    return None


def is_model_message(message: Mapping[str, Any]) -> bool:
    message_type = text_value(message.get("type"))
    return message_type is not None and message_type.lower().startswith("ai")


def has_content(message: Mapping[str, Any]) -> bool:
    content = message.get("content")
    if isinstance(content, str):
        return bool(content)
    if isinstance(content, Sequence) and not isinstance(content, bytes | bytearray):
        return bool(content)
    return False


def text_value(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _nested_message_mappings(value: Any, *, bounded_usage: bool) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        if usage_candidate_from_mapping(value, bounded_usage=bounded_usage) is not None:
            return [value]
        metadata = value.get("metadata")
        if (
            isinstance(metadata, Mapping)
            and usage_candidate_from_mapping(metadata, bounded_usage=bounded_usage) is not None
        ):
            nested_usage = dict(metadata)
            for key in ("id", "assistant_msg_id", "content", "type"):
                if key not in nested_usage and key in value:
                    nested_usage[key] = value[key]
            return [nested_usage]
        if is_model_message(value):
            return [value]
        matches: list[Mapping[str, Any]] = []
        for key in ("messages", "message", "chunk", "payload", "metadata"):
            child = value.get(key)
            if child is not None:
                matches.extend(_nested_message_mappings(child, bounded_usage=bounded_usage))
        return matches
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        matches = []
        for child in value:
            matches.extend(_nested_message_mappings(child, bounded_usage=bounded_usage))
        return matches
    return []


def _nonnegative_int(mapping: Mapping[str, Any], *keys: str, strict: bool = False) -> int | None:
    for key in keys:
        value = mapping.get(key)
        if value is None:
            continue
        if strict and type(value) is not int:
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed >= 0 else None
    return None


def _nonnegative_int_from_mappings(
    mappings: Sequence[Any], *keys: str, strict: bool = False
) -> int:
    for mapping in mappings:
        if not isinstance(mapping, Mapping):
            continue
        parsed = _nonnegative_int(mapping, *keys, strict=strict)
        if parsed is not None:
            return parsed
    return 0


class InputRate(float):
    """The price of a plain input token that also knows what cached tokens cost."""

    cache_read: float | None = None
    cache_write: float | None = None

    @classmethod
    def of(cls, plain: Any, *, cache_read: Any = None, cache_write: Any = None) -> Self | None:
        if plain is None:
            return None
        rate = cls(plain)
        rate.cache_read = None if cache_read is None else float(cache_read)
        rate.cache_write = None if cache_write is None else float(cache_write)
        return rate


def cache_writes(usage: Mapping[str, Any]) -> tuple[int, int]:
    """All cache writes, and the part that stays for an hour.

    LangChain leaves the total at zero once the provider tells the two apart.
    """
    details = _mapping_value(usage.get("input_token_details"))
    total, five_minutes, hour = (
        value if type(value := details.get(key)) is int and value > 0 else 0
        for key in ("cache_creation", "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
    )
    total = total or five_minutes + hour
    return total, min(hour, total)


def _input_cost(rate: float, tokens: int, *, read: int, written: int, hour: int) -> float:
    """The same sum as the ledger's ``price``."""
    read_rate, write_rate = getattr(rate, "cache_read", None), getattr(rate, "cache_write", None)
    hour = min(hour, written)
    return (
        max(0, tokens - read - written) * rate
        + read * (rate if read_rate is None else read_rate)
        + (written - hour) * (rate if write_rate is None else write_rate)
        + hour * (rate if write_rate is None else rate * ONE_HOUR_WRITE)
    )


def estimated_usage_cost(
    usage: Mapping[str, Any],
    *,
    prompt_tokens: int,
    completion_tokens: int,
    cache_creation_tokens: int = 0,
    cache_read_tokens: int = 0,
    cost_per_input_token: float | None,
    cost_per_output_token: float | None,
    bounded_usage: bool = False,
) -> float | None:
    """Take the gateway's price, else catalog rates that cover all tokens, else a reported total."""
    reported = usage.get("moldy_cost_usd_e8")
    if type(reported) is int and 0 <= reported < 999_999_999_950:
        return reported / 100_000_000
    has_rates = (
        (cost_per_input_token is not None or cost_per_output_token is not None)
        and (not prompt_tokens or cost_per_input_token is not None)
        and (not completion_tokens or cost_per_output_token is not None)
    )
    if has_rates and (cost_per_input_token or cost_per_output_token):
        cost = _input_cost(
            cost_per_input_token or 0,
            prompt_tokens,
            read=cache_read_tokens,
            written=cache_creation_tokens,
            hour=cache_writes(usage)[1],
        ) + completion_tokens * (cost_per_output_token or 0)
        return round(cost, 8) if cost > 0 else 0.0
    if has_rates:
        return 0.0
    return _nonnegative_float(usage, "estimated_cost", "cost_usd", bounded=bounded_usage)


def _nonnegative_float(
    mapping: Mapping[str, Any], *keys: str, bounded: bool = False
) -> float | None:
    for key in keys:
        value = mapping.get(key)
        if value is None:
            continue
        if bounded and (isinstance(value, bool) or isinstance(value, str) and len(value) > 64):
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        except OverflowError:
            if bounded:
                return None
            raise
        return parsed if parsed >= 0 else None
    return None


def _mapping_value(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
