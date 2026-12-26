from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from app.config import settings
from app.tool_gateway.contracts import ToolDescriptor
from app.tool_gateway.names import CALL_NAME


class ToolNameAmbiguous(ValueError):
    code = "tool_name_ambiguous"

    def __init__(self) -> None:
        super().__init__(self.code)


def stored_name(config: Mapping[str, Any]) -> str | None:
    value = config.get("call_name")
    if not settings.tool_call_names_stored or value is None:
        return None
    if not isinstance(value, str) or not CALL_NAME.fullmatch(value):
        raise ValueError("invalid_tool_call_name")
    return value


def stored_aliases(config: Mapping[str, Any]) -> tuple[str, ...]:
    if stored_name(config) is None:
        return ()
    return tuple(value for value in config.get("call_aliases") or () if isinstance(value, str))


def resolve_name(tools: Iterable[ToolDescriptor], name: str) -> ToolDescriptor | None:
    matches = {}
    originals = set()
    for tool in tools:
        if name == tool.call_name or name in tool.aliases:
            matches[tool.resource_key] = tool
        if name == tool.source_name:
            originals.add(tool.resource_key)
    if len(matches) > 1 or (not matches and len(originals) > 1):
        raise ToolNameAmbiguous
    return next(iter(matches.values()), None)


def link_fields(link: Any) -> dict[str, Any]:
    name = getattr(link, "call_name", None)
    if not settings.tool_call_names_stored or not name:
        return {}
    return {"call_name": name, "call_aliases": list(link.call_aliases or ())}


def model_description(config: Mapping[str, Any], description: str) -> str:
    label = str(config.get("name") or config.get("mcp_tool_name") or "")
    if not stored_name(config) or label.isascii() or description.startswith(label):
        return description
    return f"{label} — {description}" if description else label
