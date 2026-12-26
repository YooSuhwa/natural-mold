"""The name a model calls a tool by."""

from __future__ import annotations

import re
from collections.abc import Collection
from hashlib import sha256

from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES

RESERVED_TOOL_NAMES = STORED_RESERVED_TOOL_NAMES | {
    "tool_search",
    "call_tool",
    "ask_user",
    "current_datetime",
    "resolve_relative_date",
    "calculator",
    "web_search",
    "web_scraper",
    "e2e_scripted_search",
    "e2e_ui_data_demo",
    "start_async_task",
    "update_async_task",
    "cancel_async_task",
}

CALL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def with_key(name: str, kind: str, resource_key: str) -> str:
    """A name that only this tool can have. It never changes, because the key never does."""
    mark = sha256(resource_key.encode()).hexdigest()[:8]
    kept = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_-")
    if not kept or not kept[0].isalpha():
        kept = f"{kind}_{kept}" if kept else kind
    return f"{kept[:55].rstrip('_-')}_{mark}"


def call_name(name: str, kind: str, resource_key: str, taken: Collection[str]) -> str:
    """The tool's own name when it is valid and free, or one with its key."""
    if CALL_NAME.fullmatch(name) and name not in taken and name not in RESERVED_TOOL_NAMES:
        return name
    candidate = with_key(name, kind, resource_key)
    prefix, mark = candidate.rsplit("_", 1)
    suffix = 1
    while candidate in taken or candidate in RESERVED_TOOL_NAMES:
        suffix += 1
        tail = f"_{suffix}_{mark}"
        candidate = f"{prefix[: 64 - len(tail)]}{tail}"
    return candidate


def legacy_tool_name(raw_name: str, *, fallback: str = "tool") -> str:
    def normalize(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_.:-]+", "_", value).strip("_")

    cleaned = normalize(raw_name) or normalize(fallback) or "tool"
    if not re.match(r"^[A-Za-z_]", cleaned):
        cleaned = f"_{cleaned}"
    return cleaned[:128]


def qualified_mcp_name(server_name: str, identity: str, name: str) -> str:
    digest = sha256(f"{identity}\0{name}".encode()).hexdigest()[:8]
    label = re.sub(r"[^A-Za-z0-9_-]+", "_", server_name).lower()[:20].strip("_-")
    if not label[:1].isalpha():
        label = f"mcp_{label}" if label else "mcp"
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", name)
    return f"{label}_{digest}_{cleaned}"[:64]


def opaque_server_id(identity: str) -> str:
    return "srv_" + sha256(identity.encode()).hexdigest()[:16]
