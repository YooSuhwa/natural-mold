"""Root model context and tool restrictions for a server-admitted conversation goal."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from inspect import unwrap
from typing import Any

from deepagents.middleware import filesystem
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import ToolMessage
from langchain_core.messages.tool import ToolCall
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import Command

from app.agent_runtime.filesystem_permissions import UnsafeFilesystemPath, canonicalize_virtual_path
from app.agent_runtime.moldy_refused_calls import (
    GOAL_TURN,
    GOAL_TURN_OFFLINE,
    answer_refused,
    beyond_reads,
    refusal,
    shown_reason,
)
from app.agent_runtime.runtime.placed_context import RootContextMiddleware
from app.config import settings
from app.storage.artifact_paths import ArtifactPathError, validate_artifact_relative_path

GOAL_READ_BUILTINS = frozenset(
    {
        "builtin:web_search",
        "builtin:web_scraper",
        "builtin:current_datetime",
        "builtin:resolve_relative_date",
        "builtin:e2e_scripted_search",
        "builtin:e2e_ui_data_demo",
    }
)
_FS_READ = frozenset({"read_file", "ls", "glob", "grep"})
_FS_WRITE = frozenset({"write_file", "edit_file"})
type ToolResult = ToolMessage | Command[Any]


def readable_goal_tool_configs(configs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        config
        for config in configs
        if not config.get("mcp_server_url") and config.get("definition_key") in GOAL_READ_BUILTINS
    ]


def goal_setup_allowed(runtime_profile: str, configs: Iterable[Mapping[str, Any]]) -> bool:
    permitted = {
        "summarization",
        "context_editing",
        "filesystem",
        "todo_list",
        "subagent",
        "human_in_the_loop",
        "pii",
        "llm_tool_selector",
        "model_call_limit",
        "tool_retry",
        "tool_call_limit",
        "model_fallback",
        "model_retry",
        "anthropic_prompt_caching",
        "openai_moderation",
    }
    return runtime_profile == "standard" and all(
        config.get("type") in permitted for config in configs
    )


def _filesystem_tool(tool: BaseTool) -> bool:
    """Only the installed filesystem implementation (including Moldy's permission wrapper).

    User-configured registry tools and MCP servers can choose their own names. Checking the
    tool object's handler prevents an alias such as `read_file` from acquiring this authority.
    """
    if tool.name not in _FS_READ | _FS_WRITE or not isinstance(tool, StructuredTool):
        return False
    expected = f"FilesystemMiddleware._create_{tool.name}_tool.<locals>."
    handlers = [fn for fn in (tool.func, tool.coroutine) if fn is not None]
    return bool(handlers) and all(
        getattr(unwrap(fn), "__globals__", None) is vars(filesystem)
        and unwrap(fn).__qualname__.startswith(expected)
        for fn in handlers
    )


class GoalRunMiddleware(RootContextMiddleware):
    """An ``automatic`` run is sent the tools of the user's runs and may use only some of them.
    Its other calls are answered before a card asks about them, and again before a tool runs."""

    message_name = "moldy_conversation_goal"

    def __init__(
        self,
        thread_id: str,
        context: str | None,
        *,
        automatic: bool,
        read_tools: Iterable[BaseTool],
        placed: Iterable[tuple[str, str]] = (),
        keep_question: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(context, placed, keep_question)
        self.automatic = automatic
        self.prefix = f"/conversations/{thread_id}/"
        readers = tuple(read_tools)
        self._read_tools = tuple(tool for tool in readers if shown_reason(tool) is None)
        self._denied = GOAL_TURN if len(self._read_tools) == len(readers) else GOAL_TURN_OFFLINE

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        response = await super().awrap_model_call(request, handler)
        if not self.automatic:
            return response
        tools = {tool.name: tool for tool in request.tools if isinstance(tool, BaseTool)}
        limited = beyond_reads()

        async def refuse(call: ToolCall) -> ToolMessage | None:
            tool = tools.get(call["name"])
            if self._allowed(tool, call):
                return None
            return await limited(call, tool) or refusal(call, shown_reason(tool) or self._denied)

        return await answer_refused(response, refuse)

    def _allowed(self, tool: BaseTool | None, call: ToolCall) -> bool:
        if not self.automatic:
            return True
        if tool is None or tool.name != call["name"]:
            return False
        if not (any(tool is item for item in self._read_tools) or _filesystem_tool(tool)):
            return False
        if tool.name not in _FS_WRITE:
            return True
        args = call["args"]
        if tool.name == "write_file":
            content = args.get("content")
            if (
                not isinstance(content, str)
                or len(content.encode("utf-8")) > settings.artifact_max_bytes
            ):
                return False
        path = args.get("file_path")
        if not isinstance(path, str) or path.endswith("/"):
            return False
        try:
            path = canonicalize_virtual_path(path)
            if not path.startswith(self.prefix):
                return False
            validate_artifact_relative_path(path[len(self.prefix) :])
        except (UnsafeFilesystemPath, ArtifactPathError):
            return False
        return True

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], ToolResult]
    ) -> ToolResult:
        if self._allowed(request.tool, request.tool_call):
            return handler(request)
        return refusal(request.tool_call, self._denied)

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolResult]]
    ) -> ToolResult:
        if self._allowed(request.tool, request.tool_call):
            return await handler(request)
        return refusal(request.tool_call, self._denied)
