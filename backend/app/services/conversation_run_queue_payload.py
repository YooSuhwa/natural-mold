from __future__ import annotations

import hashlib
import hmac
import json
import math
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from fastapi import HTTPException

from app.models.conversation_run_input import REFUSED_PAYLOAD_DIGEST, JsonValue
from app.security.key_provider import get_active_key, get_keys

MAX_QUEUE_INPUT_BYTES = 256 * 1024
MAX_QUEUE_INPUT_DEPTH = 20


def string_content(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return None
    parts: list[str] = []
    for item in value:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, Mapping):
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts) if parts else None


def input_preview(input_payload: dict[str, Any] | None) -> str | None:
    if not isinstance(input_payload, Mapping):
        return None
    messages = input_payload.get("messages")
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if not isinstance(message, Mapping):
            continue
        role = message.get("role") or message.get("type")
        if role not in {"user", "human"}:
            continue
        return string_content(message.get("content"))
    return None


def _validate_value(value: JsonValue, *, depth: int) -> None:
    if depth > MAX_QUEUE_INPUT_DEPTH:
        raise HTTPException(status_code=422, detail="Queued input exceeds maximum nesting depth")
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise HTTPException(status_code=422, detail="Queued input must contain finite numbers")
        return
    if isinstance(value, list):
        for item in value:
            _validate_value(item, depth=depth + 1)
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            _validate_value(item, depth=depth + 1)
        return
    raise HTTPException(status_code=422, detail="Queued input must be JSON-compatible")


def _request_mac(row_id: UUID, payload: dict[str, JsonValue], key: bytes) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.new(
        key, b"refused-input\0" + row_id.bytes + canonical.encode(), hashlib.sha256
    ).hexdigest()


def refused_payload(row_id: UUID, payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Keep enough evidence to recognize a retry without keeping the request."""
    if REFUSED_PAYLOAD_DIGEST in payload:
        return payload
    return {REFUSED_PAYLOAD_DIGEST: _request_mac(row_id, payload, get_active_key().raw)}


def matches_queue_payload(
    row_id: UUID, saved: dict[str, JsonValue], submitted: dict[str, JsonValue]
) -> bool:
    digest = saved.get(REFUSED_PAYLOAD_DIGEST)
    if isinstance(digest, str):
        return any(
            hmac.compare_digest(digest, _request_mac(row_id, submitted, key.raw))
            for key in get_keys()
        )
    return saved == submitted


def validate_queue_input_payload(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    if REFUSED_PAYLOAD_DIGEST in value:
        raise HTTPException(status_code=422, detail="Reserved input payload field")
    _validate_value(value, depth=1)
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > MAX_QUEUE_INPUT_BYTES:
        raise HTTPException(status_code=422, detail="Queued input exceeds maximum size")
    return value


__all__ = [
    "JsonValue",
    "MAX_QUEUE_INPUT_BYTES",
    "MAX_QUEUE_INPUT_DEPTH",
    "validate_queue_input_payload",
    "input_preview",
    "string_content",
]
