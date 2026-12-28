"""Tool search operates only on the tools already bound to this actor and agent."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langchain.agents.middleware.tool_search import SEARCH_TOOL_NAME
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import ToolMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.tools import BaseTool

from app.config import settings
from app.tools.keys import ToolRef, ref_of

MAX_TOOL_TOKENS = 10_000
RECENT = 5


def search_metadata(ref: ToolRef) -> dict[str, Any]:
    if not ref.key.startswith(("mcp:", "tool:")):
        return {}
    return {
        "server_name": ref.source or "",
        "search_text": ref.search_text or "",
        "pinned": ref.pinned,
    }


def _external(tool: BaseTool) -> bool:
    metadata = tool.metadata or {}
    key = str(metadata.get("resource_key") or ref_of(tool).key)
    return key.startswith(("mcp:", "tool:", "provider:"))


def _recent(messages: Sequence[Any], allowed: frozenset[str]) -> set[str]:
    recent = set()
    for message in reversed(messages):
        if (
            isinstance(message, ToolMessage)
            and message.status != "error"
            and message.name in allowed
        ):
            recent.add(message.name)
            if len(recent) == RECENT:
                break
    return recent


class ToolCatalog:
    """An invocation-local snapshot. Execution still passes through the live gateway."""

    def __init__(self, tools: Sequence[BaseTool]) -> None:
        self.tools = tuple(tool for tool in tools if _external(tool))
        self.unpinned = frozenset(
            tool.name for tool in self.tools if not (tool.metadata or {}).get("pinned")
        )

    def hidden(self, state: Mapping[str, Any]) -> frozenset[str]:
        """The tools this step's model call leaves out."""
        return self.unpinned - _recent(state.get("messages", ()), self.unpinned)

    async def __call__(self, _state: Mapping[str, Any], _runtime: Any) -> Sequence[BaseTool]:
        """Pins and recent tools too: the model searches for and dispatches ones it already sees."""
        return self.tools


def sent_tools(request: ModelRequest[Any]) -> list[Any]:
    """The tools the model gets, for limits checked before tool search hides the rest."""
    if not any(getattr(tool, "name", None) == SEARCH_TOOL_NAME for tool in request.tools):
        return request.tools
    attached = [tool for tool in request.tools if isinstance(tool, BaseTool)]
    hidden = ToolCatalog(attached).hidden(request.state)
    return [tool for tool in request.tools if getattr(tool, "name", None) not in hidden]


def selected_catalog(model: Any, tools: Sequence[Any]) -> ToolCatalog | None:
    if not settings.tool_search_enabled:
        return None
    bound = [tool for tool in tools if isinstance(tool, BaseTool)]
    catalog = ToolCatalog(bound)
    if not catalog.unpinned:
        return None
    profile = getattr(model, "profile", None) or {}
    window = profile.get("max_input_tokens") if isinstance(profile, Mapping) else None
    budget = (
        min(MAX_TOOL_TOKENS, window // 10)
        if type(window) is int and window > 0
        else MAX_TOOL_TOKENS
    )
    tokens = count_tokens_approximately([], tools=list(bound))
    return catalog if tokens > budget else None
