"""Project provider-reported usage onto the fields the journal and AG-UI consume."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from app.agent_runtime.ag_ui_v1_usage import message_usage_sample, model_usage_label
from app.agent_runtime.protocol_usage_normalization import cache_writes
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import GatePolicy

_LABEL_FIELDS = {
    "metadata": (
        "provider",
        "model",
        "model_provider",
        "model_name",
        "ls_provider",
        "ls_model_name",
    ),
    "response_metadata": ("model_provider", "model_name", "model"),
}


def _reported_cost(usage: Mapping[str, Any]) -> float | None:
    value = usage.get("estimated_cost")
    if value is None:
        value = usage.get("cost_usd")
    if not isinstance(value, str | int | float) or isinstance(value, bool):
        return None
    if isinstance(value, str) and len(value) > 64:
        return None
    try:
        cost = float(value)
    except (ValueError, OverflowError):
        return None
    return cost if math.isfinite(cost) and cost >= 0 else None


async def checked_usage_fields(policy: GatePolicy, data: Mapping[str, object]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for container, fields in _LABEL_FIELDS.items():
        metadata = data.get(container)
        if not isinstance(metadata, Mapping):
            continue
        labels = {}
        for field in fields:
            label = model_usage_label(metadata.get(field))
            if label is None or is_private_egress_identifier(label):
                continue
            if await inspect_text(policy, label, direction="egress") == label:
                labels[field] = label
        if labels:
            result[container] = labels

    metadata = data.get("metadata")
    measured = message_usage_sample(data, metadata if isinstance(metadata, Mapping) else {})
    if measured is None:
        return result
    sample, source = measured
    usage: dict[str, Any] = {
        "input_tokens": sample.input_tokens,
        "output_tokens": sample.output_tokens,
    }
    if sample.input_tokens is not None and sample.output_tokens is not None:
        total = sample.input_tokens + sample.output_tokens
        if total <= (1 << 53) - 1:
            usage["total_tokens"] = total
    input_details = {}
    if sample.cached_input_tokens is not None:
        input_details["cache_read"] = sample.cached_input_tokens
    if sample.cache_write_input_tokens is not None:
        input_details["cache_creation"] = sample.cache_write_input_tokens
        if hour := cache_writes(source)[1]:
            input_details["ephemeral_1h_input_tokens"] = hour
    if input_details:
        usage["input_token_details"] = input_details
    if sample.reasoning_tokens is not None:
        usage["output_token_details"] = {"reasoning": sample.reasoning_tokens}
    gateway_cost = source.get("moldy_cost_usd_e8")
    if type(gateway_cost) is int and 0 <= gateway_cost < 999_999_999_950:
        usage["moldy_cost_usd_e8"] = gateway_cost
    cost = _reported_cost(source)
    if cost is not None:
        usage["estimated_cost"] = cost
    result["usage_metadata"] = usage
    return result
