"""A key someone else lent to a run stays out of its tool results.

The conversation keeps a tool's result as it was returned, and hides keys only when it is
read, with the keys linked at that time. Once the tool is detached or its key replaced, the
reader no longer knows the old value, so a lent key is taken out before the result is kept.
"""

from __future__ import annotations

import json
from base64 import b64encode
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from app.agent_runtime.protocol_redaction import _is_sensitive_protocol_key
from app.agent_runtime.run_secrets import collect_secret_values, collect_url_userinfo
from app.credentials.boundary import ResolvedCredential
from app.credentials.registry import registry
from app.marketplace.redaction import prepare_secret_values, replace_prepared_secret_values
from app.tool_gateway.contracts import ToolResult

BORROWED_KEY = "borrowed_key_definition"

_PLAIN_FIELDS = frozenset(
    {"token_type", "account_identifier", "oauth_connected_at", "redirect_uri", "resource"}
)
_PLAIN_HEADERS = frozenset(
    {
        "accept",
        "accept-encoding",
        "accept-language",
        "cache-control",
        "content-type",
        "origin",
        "referer",
        "user-agent",
        "x-requested-with",
    }
)


def borrowed_key(
    reader_id: UUID, resolved: ResolvedCredential | None, *header_owners: UUID | None
) -> dict[str, str]:
    """The tool config entry when ``reader_id``, whose conversation keeps the results, does
    not own the key or the headers a tool is called with."""
    owners = {*header_owners, *([resolved.credential_subject_id] if resolved else [])}
    if owners <= {reader_id}:
        return {}
    return {BORROWED_KEY: (resolved.definition_key if resolved else None) or ""}


def borrowed_values(config: Mapping[str, Any]) -> tuple[str, ...]:
    if BORROWED_KEY not in config:
        return ()
    definition = registry.get(config[BORROWED_KEY])
    plain = _PLAIN_FIELDS | (definition.plain_fields() if definition else set())
    stored = config.get("credentials") or {}
    values = collect_secret_values([stored[name] for name in stored if name not in plain])
    values |= login_pair(stored)
    values |= settings_keys(config.get("parameters"), config.get("mcp_server_url"))
    values |= _header_values(config.get("mcp_transport_headers") or {})
    collect_url_userinfo(config.get("mcp_server_url"), values)
    return prepare_secret_values(values)


def login_pair(values: Mapping[str, Any]) -> set[str]:
    """A user name and password as an HTTP Basic header sends them."""
    name, password = values.get("username"), values.get("password")
    return {b64encode(f"{name}:{password}".encode()).decode()} if name and password else set()


def settings_keys(*settings: Any) -> set[str]:
    """Keys typed into a tool's own settings or address, found by their names."""
    found: set[str] = set()
    for setting in settings:
        value = _named_values(setting) if isinstance(setting, str) else setting
        if isinstance(value, Mapping):
            for name, item in value.items():
                if str(name).lower() == "headers":
                    found |= _header_values(item)
                elif _names_a_key(str(name)):
                    found |= collect_secret_values(item)
                else:
                    found |= settings_keys(item)
        elif isinstance(value, list):
            found |= settings_keys(*value)
    return found


def _names_a_key(name: str) -> bool:
    """``secret_name`` or ``token_type`` describe a key; their values are ordinary words."""
    return _is_sensitive_protocol_key(name) and not name.lower().endswith(("name", "type"))


def _header_values(headers: Any) -> set[str]:
    named = _named_values(headers) if isinstance(headers, str) else headers
    if not isinstance(named, Mapping):
        return settings_keys(named)
    return collect_secret_values(
        [value for name, value in named.items() if not _plain_header(str(name).lower())]
    )


def _plain_header(name: str) -> bool:
    return name in _PLAIN_HEADERS or name.endswith("version")


def _named_values(text: str) -> Any:
    with suppress(ValueError):
        return json.loads(text)
    with suppress(ValueError):
        return parse_qs(urlsplit(text).query)
    return None


def without_borrowed(result: ToolResult, values: tuple[str, ...]) -> ToolResult:
    if not values:
        return result
    return replace(
        result, content=_hide(result.content, values), artifact=_hide(result.artifact, values)
    )


def _hide(value: Any, values: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return replace_prepared_secret_values(value, values, placeholder="<redacted>")
    if isinstance(value, dict):
        return {_hide(key, values): _hide(item, values) for key, item in value.items()}
    if isinstance(value, list):
        return [_hide(item, values) for item in value]
    if isinstance(value, tuple):
        return tuple(_hide(item, values) for item in value)
    return value
