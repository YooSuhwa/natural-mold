from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from string import ascii_letters, digits
from typing import Any, Final

from app.agent_runtime.memory_event_projection import MEMORY_EVENT_NAMES, MEMORY_TOOL_NAMES
from app.agent_runtime.projection_memo import repeated_text
from app.agent_runtime.run_secrets import get_run_secrets
from app.guardrails.public_sources import OMITTED, has_signed_link
from app.marketplace.redaction import prepare_secret_values, replace_prepared_secret_values
from app.schemas.conversation_graph_input import PRIVATE_STEER_CHANNELS, THINKING_PREFIX

REDACTED_MEMORY_FIELD: Final = "<redacted>"
REDACTED_SENSITIVE_FIELD: Final = "<redacted>"
_PRIVATE_KEYS: Final = PRIVATE_STEER_CHANNELS | {THINKING_PREFIX, "moldy_cost_usd_e8"}

SAFE_TOKEN_METRIC_KEYS: Final = frozenset(
    {
        "cache_creation_tokens",
        "cache_read_tokens",
        "completion_tokens",
        "estimated_cost",
        "input_token_details",
        "input_tokens",
        "output_token_details",
        "output_tokens",
        "prompt_tokens",
        "total_tokens",
        "usage",
        "usage_metadata",
    }
)

_SENSITIVE_EXACT_KEYS: Final = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "proxy_authorization",
        "cookie",
        "set-cookie",
        "set_cookie",
        "session",
        "csrf",
        "xsrf",
    }
)

_SENSITIVE_KEY_FRAGMENT: Final = (
    r"password|passwd|"
    r"api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key|"
    r"secret|"
    r"token|"
    r"access[_-]?token|refresh[_-]?token|bearer[_-]?token|"
    r"client[_-]?secret|"
    r"csrf[_-]?token|xsrf[_-]?token"
)
SENSITIVE_PROTOCOL_KEY_RE: Final = re.compile(
    rf"(?:^|[_\-])(?:{_SENSITIVE_KEY_FRAGMENT})(?:[_\-]|$)",
    re.IGNORECASE,
)

_SAFE_METRIC_KEY_RE: Final = re.compile(
    r"(?:^|[_\-])tokens$|^token_count$|_token_details$",
    re.IGNORECASE,
)

SENSITIVE_ASSIGNMENT_RE: Final = re.compile(
    r"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]++[\"']?\s*[:=]\s*[\"']?(?:Bearer\s+)?)([^\"',}\]\s]+)([\"']?)",
    re.IGNORECASE,
)
ASSIGNMENT_KEY_RE: Final = re.compile(r"([A-Za-z0-9_-]+)")

_VALUE_MASK_PATTERNS: Final = (
    (re.compile(r"\bBearer\s+[^\s;,)}\]\"']+", re.IGNORECASE), "Bearer <redacted>"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "<redacted>"),
    (re.compile(r"\b(moldy_(?:at|rt|csrf))=\S+", re.IGNORECASE), r"\1=<redacted>"),
    (
        re.compile(r"\b([a-z][a-z0-9+.\-]{0,31}://)[^/\s:@]+:[^/\s@]+(@)", re.IGNORECASE),
        r"\1<redacted>\2",
    ),
)

_KEY_CHARACTERS: Final = f"{ascii_letters}{digits}-_"
_AFTER_WRITTEN_BREAK: Final = (
    r"(?<=\\[nrt])|(?<=\\u000[AaDd9])|(?<=\\x0[AaDd9])|(?<=%0[AaDd9])|(?<=%2[02])|(?<=%3[Dd])"
)
_AFTER_COLOUR_CODE: Final = (
    r"(?<=[;\[]\dm)|(?<=[;\[]\d\dm)|(?<=[;\[]\d\d\dm)|(?<=\x1b\[[mK])|(?<=\x1b\[\dK)"
)
_KEY_BEGINS: Final = rf"(?:(?<![A-Za-z0-9])|{_AFTER_WRITTEN_BREAK}|{_AFTER_COLOUR_CODE})"
_HALF_WRITTEN_BREAK_RE: Final = re.compile(
    r"(?:\x1b(?:\[\d?)?|\\(?:u0{0,3}|x0?)?|%[0-3]?|[;\[]\d{0,3})\Z"
)
_PROVIDER_KEY_RE: Final = re.compile(
    _KEY_BEGINS + r"(?:sk-[A-Za-z0-9_-]{20,}|AIza[A-Za-z0-9_-]{35,})"
)
_RANDOM_KEY_RE: Final = re.compile(r"AIza|sk-(?:ant|proj|svcacct|admin)-|[A-Za-z0-9]{20}")
_KEY_START_RE: Final = re.compile(_KEY_BEGINS + r"(?:sk-|AIza|(?:sk?|A(?:Iz?)?)\Z)")


def mask_provider_keys(text: str) -> str:
    """Mask OpenAI, Anthropic and Google keys by their form; nobody has to open the saved key."""
    return _PROVIDER_KEY_RE.sub(
        lambda key: REDACTED_SENSITIVE_FIELD if _RANDOM_KEY_RE.search(key[0]) else key[0], text
    )


def shown_names(data: Mapping[Any, Any]) -> dict[str, str]:
    """Each name as it is shown, with the name it stands for: two hidden keys stay two entries."""
    names: dict[str, str] = {}
    repeats: dict[str, int] = {}
    for name in map(str, data):
        shown = safe = mask_provider_keys(name)
        while shown in names:
            repeats[safe] = repeats.get(safe, 1) + 1
            shown = f"{safe} ({repeats[safe]})"
        names[shown] = name
    return names


def unfinished_key(text: str) -> int:
    """Where text that is still arriving may have begun such a key, or its length."""
    found = _KEY_START_RE.search(text, len(text.rstrip(_KEY_CHARACTERS)))
    found = found or _HALF_WRITTEN_BREAK_RE.search(text, max(0, len(text) - 5))
    return found.start() if found else len(text)


def redact_protocol_data(
    method: str,
    data: Any,
    *,
    redact_memory: bool = True,
    secret_values: Iterable[str] | None = None,
) -> Any:
    """Mask secrets in a protocol event payload before egress (ADR-021).

    Two layers, value-based first:

    1. ``_mask_known_values`` — exact-substring replace every plaintext secret
       injected into the current run. ``secret_values`` defaults to the
       run-scoped ContextVar (:func:`app.agent_runtime.run_secrets.get_run_secrets`),
       so the five call sites stay unchanged and get values implicitly. A
       ``None`` ContextVar (unit tests / trigger mode) makes this a no-op.
    2. The legacy key/value heuristics — fallback for secrets not in the run
       set (e.g. tokens the LLM generated in its own response).
    """

    if secret_values is None:
        secret_values = get_run_secrets()
    masked = _mask_known_values(data, secret_values)

    redacted = _redact_sensitive_keys(masked)
    if redact_memory:
        return redact_memory_content(method, redacted)
    return redacted


def redact_memory_content(method: str, data: Any) -> Any:
    """Memory-only redaction layer — mask memory content, nothing else (W2-3).

    Cheap by design (name-matched, shallow copies): the persistence path calls
    this on data that already went through the full wire-pass redaction
    (``redact_protocol_data(..., redact_memory=False)``), so re-running the
    per-node value/key recursion would only duplicate work (BE-P5(b)).
    """

    if method == "tools":
        return _redact_tool_event(data)
    if method == "custom":
        return _redact_custom_event(data)
    if method == "messages":
        return _redact_memory_tool_messages(data)
    return data


MEMORY_RESULT_TOOL_NAMES: Final = frozenset({"search_memory"})
_RESULT_KEYS: Final = ("output", "result", "content")


def _redact_memory_tool_messages(data: Any) -> Any:
    if isinstance(data, Mapping):
        kind = _text(data.get("type"))
        if kind in {"tool", "ToolMessage"} and _text(data.get("name")) in MEMORY_RESULT_TOOL_NAMES:
            return {**dict(data), "content": REDACTED_MEMORY_FIELD}
        return data
    if isinstance(data, list | tuple):
        return [_redact_memory_tool_messages(item) for item in data]
    return data


def _mask_known_values(data: Any, secret_values: Iterable[str] | None) -> Any:
    """Recurse the payload, exact-replacing known secret values in str leaves.

    Returns ``data`` unchanged when there are no secrets to mask (fast path
    for the common ContextVar-unset case). Both Mapping *keys* and *values* are
    scanned: a secret echoed as a dict key (``{api_key_value: {...}}``) would
    otherwise survive value-only masking (ADR-021 — key heuristics only catch
    sensitive key *names*, not keys that ARE injected secret values). The
    shared :func:`replace_secret_values` core sorts length-desc, drops ``<5``
    and does a pure ``str.replace`` (no regex / no ReDoS).
    """

    if not secret_values:
        return data
    secrets = prepare_secret_values(secret_values)
    if not secrets:
        return data
    return _mask_values_recursive(data, secrets)


def _mask_values_recursive(data: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(data, Mapping):
        return {
            (
                replace_prepared_secret_values(key, secrets, placeholder=REDACTED_SENSITIVE_FIELD)
                if isinstance(key, str)
                else key
            ): _mask_values_recursive(value, secrets)
            for key, value in data.items()
            if key not in _PRIVATE_KEYS
        }
    if isinstance(data, Sequence) and not isinstance(data, str | bytes | bytearray):
        return [_mask_values_recursive(item, secrets) for item in data]
    if isinstance(data, str):
        return replace_prepared_secret_values(data, secrets, placeholder=REDACTED_SENSITIVE_FIELD)
    return data


def _redact_sensitive_keys(data: Any, *, drop_private_channels: bool = True) -> Any:
    if isinstance(data, Mapping):
        return {
            shown: (
                REDACTED_SENSITIVE_FIELD
                if _is_sensitive_protocol_key(str(key))
                else _redact_sensitive_keys(value, drop_private_channels=drop_private_channels)
            )
            for shown, (key, value) in zip(shown_names(data), data.items(), strict=True)
            if not (drop_private_channels and key in _PRIVATE_KEYS)
        }
    if isinstance(data, Sequence) and not isinstance(data, str | bytes | bytearray):
        return [
            _redact_sensitive_keys(item, drop_private_channels=drop_private_channels)
            for item in data
        ]
    if isinstance(data, str):
        return _redact_sensitive_string(data)
    return data


def _normalize_key(key: str) -> str:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key.strip())
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", spaced)
    return spaced.lower()


@repeated_text
def _is_sensitive_protocol_key(key: str) -> bool:
    normalized = _normalize_key(key)
    if normalized in SAFE_TOKEN_METRIC_KEYS or _SAFE_METRIC_KEY_RE.search(normalized):
        return False
    if normalized in _SENSITIVE_EXACT_KEYS:
        return True
    return SENSITIVE_PROTOCOL_KEY_RE.search(normalized) is not None


@repeated_text
def _redact_sensitive_string(data: str) -> str:
    parsed = _parse_json_container(data)
    if parsed is not None:
        redacted = _redact_sensitive_keys(parsed, drop_private_channels=False)
        if redacted != parsed:
            return json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))
    if ("?" in data or "%3f" in data.lower()) and has_signed_link(data):
        return OMITTED
    masked = SENSITIVE_ASSIGNMENT_RE.sub(_redact_assignment_match, data)
    return _mask_sensitive_values(masked)


def _mask_sensitive_values(data: str) -> str:
    for pattern, replacement in _VALUE_MASK_PATTERNS:
        data = pattern.sub(replacement, data)
    return mask_provider_keys(data)


def _parse_json_container(data: str) -> Any | None:
    stripped = data.strip()
    if not stripped or stripped[0] not in "[{":
        return None
    try:
        parsed = json.loads(data)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, Mapping | Sequence) else None


def _redact_assignment_match(match: re.Match[str]) -> str:
    prefix = match.group(1)
    key_match = ASSIGNMENT_KEY_RE.match(prefix)
    if key_match and not _is_sensitive_protocol_key(key_match.group(1)[-64:]):
        return match.group(0)
    return f"{prefix}{REDACTED_SENSITIVE_FIELD}{match.group(3)}"


def _redact_tool_event(data: Any) -> Any:
    if not isinstance(data, Mapping):
        return data
    tool_name = _text(data.get("name") or data.get("tool_name") or data.get("tool"))
    if tool_name in MEMORY_RESULT_TOOL_NAMES:
        return {
            **dict(data),
            **{key: REDACTED_MEMORY_FIELD for key in _RESULT_KEYS if data.get(key) is not None},
        }
    if tool_name not in MEMORY_TOOL_NAMES:
        return data

    safe = dict(data)
    for args_key in ("args", "parameters"):
        args = safe.get(args_key)
        if isinstance(args, Mapping):
            safe[args_key] = _redact_memory_mapping(args)
    return safe


_MEMORY_RECALLED_NAMES: Final = frozenset({"moldy.memory_recalled", "memory_recalled"})

_SKILL_BUILDER_PASSTHROUGH_NAMES: Final = frozenset(
    {"moldy.skill_draft", "skill_draft", "moldy.skill_validation", "skill_validation"}
)


def _redact_custom_event(data: Any) -> Any:
    if not isinstance(data, Mapping):
        return data
    name = _text(data.get("name") or data.get("channel"))
    payload = data.get("payload")
    if not isinstance(payload, Mapping):
        return data
    if name in _SKILL_BUILDER_PASSTHROUGH_NAMES:
        return data
    if name in _MEMORY_RECALLED_NAMES:
        memories = payload.get("memories")
        safe_payload = _redact_memory_mapping(payload)
        if isinstance(memories, list):
            safe_payload["memories"] = [
                _redact_memory_mapping(brief) if isinstance(brief, Mapping) else brief
                for brief in memories
            ]
        return {**dict(data), "payload": safe_payload}
    if name not in MEMORY_EVENT_NAMES:
        return data
    return {**dict(data), "payload": _redact_memory_mapping(payload)}


def _redact_memory_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    safe = dict(data)
    if "content" in safe:
        safe["content"] = REDACTED_MEMORY_FIELD
    if safe.get("reason") is not None:
        safe["reason"] = REDACTED_MEMORY_FIELD
    return safe


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""
