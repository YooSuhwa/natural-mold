from __future__ import annotations

import json
import unicodedata
from collections import Counter

from app.execution_digest import canonical_bytes

from .agent_messages import request_options

_AUTO_TOOL_PROMPT = 675
_CHAT_MESSAGE = 3
_CHAT_PRIMING = 3
_FUNCTION_START = 10
_FUNCTION_END = 12
_PROPERTY_GROUP = 3
_PROPERTY = 3
_ENUM_ITEM = 3


def _schema_tokens(node: object) -> int:
    if isinstance(node, list):
        return sum(_schema_tokens(item) for item in node)
    if not isinstance(node, dict):
        return 0
    total = 0
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):
            total += _PROPERTY_GROUP + _PROPERTY * len(value)
            total += sum(_schema_tokens(item) for item in value.values())
        elif key == "enum" and isinstance(value, list):
            total += _ENUM_ITEM * len(value)
        else:
            total += _schema_tokens(value)
    return total


def _chat_framing(messages: list[dict], tools: list[dict]) -> int:
    if any(
        not isinstance(message["content"], str | None) or "audio" in message for message in messages
    ):
        raise ValueError
    calls = sum(len(message.get("tool_calls", ())) for message in messages)
    framing = _CHAT_PRIMING + _CHAT_MESSAGE * (len(messages) + calls)
    if tools:
        framing += _FUNCTION_END
        for tool in tools:
            if tool["type"] != "function" or set(tool) != {"type", "function"}:
                raise ValueError
            schema = tool["function"]["parameters"]
            framing += _FUNCTION_START + _schema_tokens(schema)
    return framing


def _claude_framing(messages: list[dict], tools: list[dict]) -> int:
    framing = _AUTO_TOOL_PROMPT if tools else 0
    for message in messages:
        blocks = message["content"]
        if isinstance(blocks, list):
            for block in blocks:
                if (
                    block["type"] not in {"text", "tool_use", "tool_result"}
                    or "cache_control" in block
                    or block["type"] == "tool_result"
                    and not isinstance(block["content"], str)
                ):
                    raise ValueError
                envelope = {k: block[k] for k in ("type", "id", "tool_use_id") if k in block}
                framing += len(canonical_bytes(envelope))
        else:
            for call in message.get("tool_calls", ()):
                framing += len(canonical_bytes({"type": "tool_use", "id": call["id"]}))
            if message["role"] == "tool":
                framing += len(
                    canonical_bytes({"type": "tool_result", "tool_use_id": message["tool_call_id"]})
                )
    return framing


def _normalization_growth(body: bytes) -> int:
    if body.isascii():
        return 0
    return sum(
        count * max(0, len(unicodedata.normalize("NFKC", char).encode()) - len(char.encode()))
        for char, count in Counter(body.decode()).items()
        if not char.isascii()
    )


def input_token_budget(provider: str, model: str, body: bytes, output_limit: int) -> int:
    request = json.loads(body)
    messages, tools = request.pop("messages"), request.pop("tools", [])
    if provider == "anthropic" and (
        not isinstance(request.pop("system"), str)
        or any(set(tool) != {"name", "description", "input_schema"} for tool in tools)
    ):
        raise ValueError
    if canonical_bytes(request) != canonical_bytes(request_options(provider, model, output_limit)):
        raise ValueError
    if provider == "openai":
        return len(body) + _chat_framing(messages, tools)
    expanded = len(body) + _normalization_growth(body)
    if provider == "anthropic":
        return expanded + _claude_framing(messages, tools)
    if provider == "openai_compatible":
        return expanded + max(_chat_framing(messages, tools), _claude_framing(messages, tools))
    raise ValueError
