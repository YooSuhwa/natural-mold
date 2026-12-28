"""Resource keys: what a tool setting is attached to (tool-governance-plan 3.2).

A setting names a tool by its row. The model uses the name stored on the link to the
agent. Settings and runs saved before names were stored can carry a previous name.

* ``mcp:<mcp_tools.id>`` — an MCP tool; ``mcp_server:<mcp_servers.id>`` — its server;
* ``tool:<tools.id>`` — a registered tool;
* ``builtin:<name>`` — a tool the product builds itself (``web_search``, ``write_file``, …);
* ``skill:<skills.id>`` — a skill, run through the one tool ``execute_in_skill``;
  ``agent:<agents.id>`` — a child agent, reached through the one tool ``task``. These are
  *parts* of a tool: which one a call means is read from its arguments (plan 3.8).

The key travels in the tool object's metadata next to its risk level, with the name the
tool had before any run-time rename (settings saved by name are still read through it).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from langchain_core.tools import BaseTool

KEY_METADATA: Final = "moldy_resource"
PARTS_METADATA: Final = "moldy_parts"
ASKS_FIRST: Final = "asks_first"
SKILL_TOOL: Final = "execute_in_skill"
DELEGATION_TOOL: Final = "task"
START_BACKGROUND_TOOL: Final = "start_async_task"
BACKGROUND_DELEGATION_TOOLS: Final = frozenset(
    {START_BACKGROUND_TOOL, "update_async_task", "cancel_async_task"}
)
PREFIXES: Final = ("mcp:", "mcp_server:", "tool:", "builtin:", "skill:", "agent:", "provider:")


def provider_key(provider: str, definition: str, tool: str) -> str:
    key = f"provider:{provider}:{definition}:{tool}"
    if (
        len(key) > 120
        or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,39}", provider)
        or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,79}", definition)
        or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", tool)
    ):
        raise ValueError(
            "도구 식별자는 영문, 숫자, 밑줄, 붙임표, 점으로 전체 120자 이내로 작성하세요."
        )
    return key


@dataclass(frozen=True, slots=True)
class ToolRef:
    """One tool as a setting sees it."""

    key: str
    name: str
    server: str | None = None
    source: str | None = field(default=None, compare=False)
    default: Mapping[str, Any] | None = field(default=None, compare=False)
    asks_first: bool = field(default=False, compare=False)
    aliases: tuple[str, ...] = field(default=(), compare=False)
    previous: str | None = field(default=None, compare=False)
    effective_tier: int | None = field(default=None, compare=False)
    tool_fingerprint: str | None = field(default=None, compare=False)
    search_text: str | None = field(default=None, compare=False, repr=False)
    pinned: bool = field(default=False, compare=False)
    label: str | None = field(default=None, compare=False)

    @property
    def policy_names(self) -> tuple[str, ...]:
        """Old names may still require approval even if shared by different resources."""
        names = (self.name, *self.aliases)
        return (*names, self.previous) if self.previous else names


def is_key(value: str) -> bool:
    if value.startswith("provider:"):
        parts = value.split(":")
        if len(parts) != 4:
            return False
        try:
            return value == provider_key(parts[1], parts[2], parts[3])
        except ValueError:
            return False
    return value.startswith(PREFIXES)


def builtin_key(name: str) -> str:
    return f"builtin:{name}"


def server_key(server_id: Any) -> str | None:
    return f"mcp_server:{server_id}" if server_id else None


def resolved_default(
    tool: Mapping[str, Any] | None, server: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """The default a tool carries: its own, else its server's (plan 3.3: tool → server)."""
    for layer, value in (("tool", tool), ("server", server)):
        if isinstance(value, Mapping) and value.get("mode"):
            return {"mode": value["mode"], "rule": value.get("rule"), "layer": layer}
    return None


def default_config(
    tool: Mapping[str, Any] | None, server: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The ``approval_default`` entry of a tool config; absent when no default is set, so a
    config without one is byte-for-byte what it was before defaults existed."""
    found = resolved_default(tool, server)
    return {"approval_default": found} if found else {}


def ref_from_config(config: Mapping[str, Any], *, name: str) -> ToolRef:
    """The ref of a ``build_tools_config`` entry; ``name`` is its un-renamed run-time name."""
    from app.tool_gateway.names import legacy_tool_name
    from app.tool_gateway.registry import stored_aliases, stored_name

    definition = str(config.get("definition_key") or "")
    if definition == "provider":
        key = str(config.get("resource_key") or "")
        if not key.startswith("provider:") or not is_key(key):
            raise ValueError("공급자 도구 식별자를 확인해 주세요.")
        return ToolRef(
            key,
            str(config.get("call_name") or name),
            source=config.get("provider_key"),
            effective_tier=config.get("effective_tier"),
            tool_fingerprint=config.get("tool_fingerprint"),
            label=config.get("name"),
        )
    previous = None
    aliases = stored_aliases(config)
    if assigned := stored_name(config):
        name = assigned
        original = str(config.get("mcp_tool_name") or config.get("name") or "")
        if definition != "mcp":
            original = legacy_tool_name(original, fallback=definition)
        if original and original != name and original not in aliases:
            previous = original
    label = str(config.get("mcp_tool_name") or config.get("name") or "")
    label = label if label != name else None
    default = config.get("approval_default")
    default = default if isinstance(default, Mapping) else None
    if definition == "mcp":
        tool_id = config.get("mcp_tool_id")
        if tool_id:
            return ToolRef(
                f"mcp:{tool_id}",
                name,
                server_key(config.get("mcp_server_id")),
                config.get("mcp_server_name"),
                default,
                bool(config.get(ASKS_FIRST)),
                aliases,
                previous,
                config.get("effective_tier"),
                config.get("tool_fingerprint"),
                search_text=config.get("search_text"),
                pinned=config.get("pinned") is True,
                label=label or None,
            )
        return ToolRef(builtin_key(name), name)
    tool_id = config.get("tool_id")
    if definition.startswith("builtin:") or not tool_id:
        return ToolRef(builtin_key(name), name)
    return ToolRef(
        f"tool:{tool_id}",
        name,
        default=default,
        asks_first=bool(config.get(ASKS_FIRST)),
        aliases=aliases,
        previous=previous,
        effective_tier=config.get("effective_tier"),
        tool_fingerprint=config.get("tool_fingerprint"),
        search_text=config.get("search_text"),
        pinned=config.get("pinned") is True,
        label=label or None,
    )


def attach_tool_ref(tool: BaseTool, ref: ToolRef) -> BaseTool:
    from app.tool_gateway.catalog import search_metadata

    current = {**(getattr(tool, "metadata", None) or {}), **search_metadata(ref)}
    current[KEY_METADATA] = {
        "key": ref.key,
        "name": ref.name,
        "server": ref.server,
        "default": dict(ref.default) if ref.default else None,
        **({ASKS_FIRST: True} if ref.asks_first else {}),
        **({"aliases": list(ref.aliases)} if ref.aliases else {}),
        **({"previous": ref.previous} if ref.previous else {}),
        **(
            {"effective_tier": ref.effective_tier, "tool_fingerprint": ref.tool_fingerprint}
            if ref.effective_tier is not None
            else {}
        ),
    }
    try:
        tool.metadata = current
    except Exception:
        object.__setattr__(tool, "metadata", current)
    return tool


def ref_of(tool: BaseTool | str) -> ToolRef:
    """A tool's ref; one without metadata (Deep Agents' own tools) is a builtin by name."""
    if isinstance(tool, str):
        return ToolRef(builtin_key(tool), tool)
    raw = (getattr(tool, "metadata", None) or {}).get(KEY_METADATA)
    if isinstance(raw, Mapping) and raw.get("key"):
        default = raw.get("default")
        return ToolRef(
            str(raw["key"]),
            str(raw.get("name") or tool.name),
            raw.get("server"),
            default=default if isinstance(default, Mapping) else None,
            asks_first=bool(raw.get(ASKS_FIRST)),
            aliases=tuple(raw.get("aliases") or ()),
            previous=raw.get("previous"),
            effective_tier=raw.get("effective_tier"),
            tool_fingerprint=raw.get("tool_fingerprint"),
            source=(tool.metadata or {}).get("server_name"),
            search_text=(tool.metadata or {}).get("search_text"),
            pinned=(tool.metadata or {}).get("pinned") is True,
        )
    return ToolRef(builtin_key(tool.name), tool.name)


def skill_ref(skill: Mapping[str, Any]) -> ToolRef:
    """A skill as a part of ``execute_in_skill``; ``skill`` is its runtime dict."""
    return ToolRef(
        f"skill:{skill['id']}",
        str(skill.get("slug") or skill.get("name") or skill["id"]),
        builtin_key(SKILL_TOOL),
        skill.get("name"),
        resolved_default(skill.get("approval_default")),
        bool(skill.get(ASKS_FIRST)),
    )


def agent_ref(agent_id: Any, name: str) -> ToolRef:
    """A child agent as a part of ``task``."""
    return ToolRef(f"agent:{agent_id}", name, builtin_key(DELEGATION_TOOL), name)


def delegated(ref: ToolRef) -> ToolRef | None:
    """A background task tool as an approval decision sees it: handing work to a child
    agent like ``task``, only without waiting for it. ``None`` for any other tool (also
    for an agent's own tool that happens to carry one of these names)."""
    if ref.name in BACKGROUND_DELEGATION_TOOLS and ref.key == builtin_key(ref.name):
        return ToolRef(ref.key, ref.name, builtin_key(DELEGATION_TOOL), ref.source, ref.default)
    return None


def attach_parts(tool: BaseTool, parts: Mapping[str, ToolRef]) -> BaseTool:
    """``parts``: the value a call's argument carries (a skill's slug) → that part's ref."""
    current = dict(getattr(tool, "metadata", None) or {})
    current[PARTS_METADATA] = dict(parts)
    try:
        tool.metadata = current
    except Exception:
        object.__setattr__(tool, "metadata", current)
    return tool


def parts_of(tool: BaseTool | str) -> dict[str, ToolRef]:
    if isinstance(tool, str):
        return {}
    raw = (getattr(tool, "metadata", None) or {}).get(PARTS_METADATA)
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, ToolRef)}


def part_named(tool_name: str, args: Any) -> str | None:
    """Which part a call of ``tool_name`` means, from its arguments (as the tool reads them)."""
    if not isinstance(args, Mapping):
        return None
    if tool_name == SKILL_TOOL:
        directory = args.get("skill_directory")
        if not isinstance(directory, str):
            return None
        return Path(directory.strip("/")).name or None
    if tool_name in (DELEGATION_TOOL, START_BACKGROUND_TOOL):
        child = args.get("subagent_type")
        return child if isinstance(child, str) else None
    return None


def ambiguous_names(refs: Iterable[ToolRef]) -> frozenset[str]:
    """Names more than one of these tools carries (a name setting cannot tell them apart)."""
    seen: dict[str, str] = {}
    twice: set[str] = set()
    for ref in refs:
        if seen.setdefault(ref.name, ref.key) != ref.key:
            twice.add(ref.name)
    return frozenset(twice)


def resolve(refs: Iterable[ToolRef], value: str) -> ToolRef | None:
    """The one tool ``value`` names: a key, or a name only one of ``refs`` carries."""
    listed = list(refs)
    for ref in listed:
        if ref.key == value:
            return ref
    named = {ref.key: ref for ref in listed if ref.name == value or value in ref.aliases}
    return next(iter(named.values())) if len(named) == 1 else None


__all__ = [
    "KEY_METADATA",
    "DELEGATION_TOOL",
    "BACKGROUND_DELEGATION_TOOLS",
    "PARTS_METADATA",
    "START_BACKGROUND_TOOL",
    "SKILL_TOOL",
    "ToolRef",
    "agent_ref",
    "ambiguous_names",
    "attach_parts",
    "attach_tool_ref",
    "delegated",
    "part_named",
    "parts_of",
    "skill_ref",
    "builtin_key",
    "default_config",
    "is_key",
    "provider_key",
    "ref_from_config",
    "ref_of",
    "resolve",
    "resolved_default",
    "server_key",
]
