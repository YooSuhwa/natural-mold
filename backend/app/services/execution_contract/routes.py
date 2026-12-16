"""S0 only enrolls ordinary UI chat. Other paths keep their native admission."""

from typing import Literal

from app.agent_runtime.prepared_run_input_policy import is_legacy_fallback


def route(
    source: str, *, interactive: bool = False, web_tool: bool = False, uses_tool: bool = False
) -> Literal["native", "unsupported", "chat"]:
    if source == "chat":
        return "chat"
    if source in {"api", "trigger", "workflow"}:
        return "unsupported" if interactive else "native"
    if source == "room_text":
        return "unsupported" if uses_tool or web_tool else "native"
    if source == "goal":
        return "unsupported" if web_tool else "native"
    return "unsupported"


def may_fallback(reason: str, *, materialized: bool, legacy_safe: bool) -> bool:
    return legacy_safe and not materialized and is_legacy_fallback(reason)
