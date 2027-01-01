"""Fail-closed adapter around Deep Agents filesystem tools."""

from __future__ import annotations

import re
from functools import wraps
from typing import Any, Final

from deepagents.backends import CompositeBackend, FilesystemBackend
from deepagents.backends.protocol import BackendProtocol
from deepagents.backends.utils import EMPTY_OLD_STRING_ERROR
from deepagents.middleware.filesystem import FilesystemMiddleware, FilesystemPermission, FsToolName
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import Command

from app.agent_runtime.filesystem_permissions import (
    FILESYSTEM_PERMISSION_DENIED,
    UnsafeFilesystemPath,
    calculate_filesystem_access,
    validate_search_pattern,
)
from app.agent_runtime.offload_protocol_string_projection import supplied_result_path
from app.agent_runtime.runtime.tool_texts import told
from app.agent_runtime.runtime_filesystem_secure_fd import NOTHING_THERE
from app.chat_recovery.review_dispatch import refused_before_dispatch, settled_failure

_PATH_ARGUMENTS: Final = {
    "ls": "path",
    "read_file": "file_path",
    "write_file": "file_path",
    "edit_file": "file_path",
    "glob": "path",
    "grep": "path",
}
_READS: Final = frozenset({"ls", "read_file", "glob", "grep"})
_MODEL_MISTAKES: Final = (
    NOTHING_THERE,
    "Line offset ",
    "String ",
    EMPTY_OLD_STRING_ERROR.removeprefix("Error: "),
)
"""How errors begin that name nothing of the server and say that no file was changed."""


def _denial(tool_name: str, runtime: Any) -> ToolMessage:
    return ToolMessage(
        content=FILESYSTEM_PERMISSION_DENIED,
        name=tool_name,
        tool_call_id=getattr(runtime, "tool_call_id", "filesystem-denied"),
        status="error",
    )


def _failure(tool_name: str, runtime: Any) -> ToolMessage:
    """What a tool that did run says. Only a read is sure to have changed nothing."""
    failed = _denial(tool_name, runtime)
    return settled_failure(failed) if tool_name in _READS else failed


def _backend_and_key(backend: BackendProtocol, path: str) -> tuple[BackendProtocol, str]:
    if not isinstance(backend, CompositeBackend):
        return backend, path
    for prefix, routed in backend.sorted_routes:
        if path.startswith(prefix):
            return _backend_and_key(routed, f"/{path.removeprefix(prefix)}")
    return _backend_and_key(backend.default, path)


def _has_symlink_component(backend: BackendProtocol, path: str) -> bool:
    resolved_backend, key = _backend_and_key(backend, path)
    if not isinstance(resolved_backend, FilesystemBackend) or not resolved_backend.virtual_mode:
        return False
    current = resolved_backend.cwd
    for part in key.strip("/").split("/"):
        if not part:
            continue
        current = current / part
        try:
            if current.is_symlink():
                return True
        except OSError:
            return True
        if not current.exists():
            break
    return False


def _backend_is_safe(backend: BackendProtocol, path: str) -> bool:
    resolved_backend, _key = _backend_and_key(backend, path)
    return not isinstance(resolved_backend, FilesystemBackend) or bool(
        getattr(resolved_backend, "_moldy_dirfd_safe", False)
    )


def _require_safe_backend(backend: BackendProtocol) -> None:
    if isinstance(backend, CompositeBackend):
        _require_safe_backend(backend.default)
        for _prefix, routed in backend.sorted_routes:
            _require_safe_backend(routed)
        return
    if isinstance(backend, FilesystemBackend) and not getattr(backend, "_moldy_dirfd_safe", False):
        raise ValueError("scoped filesystem permissions require a secure runtime backend")


def _exact_result(backend: BackendProtocol, path: str, runtime: Any) -> str:
    """An omitted basename can only refer to an unambiguous pointer supplied in this turn."""
    if not isinstance(backend, CompositeBackend) or not backend.artifacts_root:
        return path
    prefix = f"{backend.artifacts_root}/large_tool_results"
    if path not in (prefix, prefix + "/"):
        return path
    found = None
    state = getattr(runtime, "state", None)
    if not isinstance(state, dict):
        return path
    messages = state.get("messages")
    if not isinstance(messages, (list, tuple)):
        return path
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return found or path
        if not isinstance(message, ToolMessage) or message.status != "success":
            continue
        if not isinstance(message.content, str) or not message.tool_call_id:
            continue
        pointer = supplied_result_path(message.content, message.tool_call_id)
        if not pointer:
            continue
        if not pointer.startswith(prefix + "/") or (found and pointer != found):
            return path
        found = pointer
    return path


def _skill_entry_path(path: str, permissions: list[FilesystemPermission]) -> str:
    """A gateway may mask the numeric middle of the mounted thread UUID as a phone."""
    match = re.fullmatch(
        r"/runtime/([a-f0-9]{8}-[a-f0-9])\[PHONE_MASKED\](-[a-f0-9]{12})"
        r"((?:/agents/agent_[a-f0-9]{8})?/skills/[a-zA-Z0-9_-]+)/SKILL\.md",
        path,
    )
    if not match:
        return path
    prefix, suffix, skill = match.groups()
    pattern = re.compile(
        rf"/runtime/{prefix}[0-9]{{3}}-[0-9]{{4}}-[0-9]{{4}}{suffix}{re.escape(skill)}"
    )
    roots = {
        root
        for rule in permissions
        if rule.mode == "allow" and "read" in rule.operations
        for root in rule.paths
        if pattern.fullmatch(root)
    }
    return f"{roots.pop()}/SKILL.md" if len(roots) == 1 else path


def _guarded_arguments(
    tool_name: str,
    backend: BackendProtocol,
    permissions: list[FilesystemPermission],
    kwargs: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    if tool_name == "execute":
        return kwargs, False
    path_argument = _PATH_ARGUMENTS[tool_name]
    raw_path = kwargs.get(path_argument)
    if raw_path is None and tool_name in {"glob", "grep"}:
        raw_path = "/"
    if not isinstance(raw_path, str):
        return kwargs, False
    if tool_name == "read_file" and "[PHONE_MASKED]" in raw_path:
        raw_path = _skill_entry_path(raw_path, permissions)
    if tool_name == "grep" and kwargs.get("glob") is None:
        raw_path = _exact_result(backend, raw_path, kwargs.get("runtime"))
    operation = "write" if tool_name in {"write_file", "edit_file"} else "read"
    try:
        access, canonical = calculate_filesystem_access(permissions, operation, raw_path)
        if tool_name == "glob":
            validate_search_pattern(kwargs.get("pattern"))
        elif tool_name == "grep":
            validate_search_pattern(kwargs.get("glob"))
    except UnsafeFilesystemPath:
        return kwargs, False
    if (
        access not in {"allow", "interrupt"}
        or not _backend_is_safe(backend, canonical)
        or _has_symlink_component(backend, canonical)
    ):
        return kwargs, False
    guarded = dict(kwargs)
    if path_argument in guarded:
        guarded[path_argument] = canonical
    return guarded, True


def _safe_result(
    result: ToolMessage | Command,
    tool_name: str,
    runtime: Any,
    backend: BackendProtocol,
    guarded: dict[str, Any],
) -> ToolMessage | Command:
    if isinstance(result, Command):
        return result
    path_argument = _PATH_ARGUMENTS.get(tool_name)
    guarded_path = guarded.get(path_argument) if path_argument else None
    if not isinstance(guarded_path, str) or _has_symlink_component(backend, guarded_path):
        return _failure(tool_name, runtime)
    if result.status != "error":
        return result
    if result.text.removeprefix("Error: ").startswith(_MODEL_MISTAKES):
        return settled_failure(result)
    return _failure(tool_name, runtime)


def _guard_tool(
    tool: BaseTool,
    backend: BackendProtocol,
    permissions: list[FilesystemPermission],
) -> BaseTool:
    if not isinstance(tool, StructuredTool):
        return tool
    original = tool.func
    original_async = tool.coroutine
    if original is None or original_async is None:
        return tool

    @wraps(original)
    def guarded_sync(*args: Any, **kwargs: Any) -> ToolMessage | Command:
        runtime = kwargs.get("runtime")
        guarded, allowed = _guarded_arguments(tool.name, backend, permissions, kwargs)
        if not allowed:
            return refused_before_dispatch(_denial(tool.name, runtime))
        try:
            result = original(*args, **guarded)
        except (OSError, RuntimeError, ValueError):
            return _failure(tool.name, runtime)
        return _safe_result(result, tool.name, runtime, backend, guarded)

    @wraps(original_async)
    async def guarded_async(*args: Any, **kwargs: Any) -> ToolMessage | Command:
        runtime = kwargs.get("runtime")
        guarded, allowed = _guarded_arguments(tool.name, backend, permissions, kwargs)
        if not allowed:
            return refused_before_dispatch(_denial(tool.name, runtime))
        try:
            result = await original_async(*args, **guarded)
        except (OSError, RuntimeError, ValueError):
            return _failure(tool.name, runtime)
        return _safe_result(result, tool.name, runtime, backend, guarded)

    if tool.name == "grep":
        tool.description = (
            "For saved large results, search only the exact supplied file path without glob. "
            "Use output_mode='content' to see matching lines. Never search offload directories "
            "or conversation history. Use read_file with offset and limit for more context.\n\n"
            + tool.description.partition("Offloaded large tool results live under")[0].rstrip()
        )
    tool.func = guarded_sync
    tool.coroutine = guarded_async
    return tool


class MoldyFilesystemMiddleware(FilesystemMiddleware):
    """Deep Agents filesystem surface with pre-backend fail-closed guards."""

    @property
    def name(self) -> str:
        return "FilesystemMiddleware"

    def __init__(
        self,
        *,
        backend: BackendProtocol,
        tools: list[FsToolName],
        permissions: list[FilesystemPermission] | None,
    ) -> None:
        if permissions is not None:
            _require_safe_backend(backend)
        effective_permissions = None if permissions is None else list(permissions)
        self._moldy_permissions = effective_permissions
        super().__init__(
            backend=backend,
            tools=tools,
            permissions=None if permissions is None else [],
        )
        if effective_permissions is not None:
            self._permissions = effective_permissions

    def _create_tools(self) -> list[BaseTool]:
        """Guard every tool build, including Deep Agents' ``_with_permissions`` copy.

        Deep Agents 0.7.30+ copies the filesystem middleware with the agent's rules
        and rebuilds its tools; guarding only in ``__init__`` lost the guard there.
        """
        tools = told(super()._create_tools())
        permissions = self._moldy_permissions
        if permissions is None:
            return tools
        return [_guard_tool(tool, self.backend, permissions) for tool in tools]


__all__ = ["MoldyFilesystemMiddleware"]
