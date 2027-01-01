"""DeepAgents filesystem permission policy for Moldy runtime paths."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from deepagents.middleware.filesystem import FilesystemPermission
from wcmatch import glob as wcglob

FilesystemAccess = Literal["allow", "deny", "interrupt"]
FilesystemOperation = Literal["read", "write"]
FILESYSTEM_PERMISSION_DENIED: Final = "Error: filesystem permission denied"
FILE_TOOLS: Final = frozenset({"ls", "read_file", "write_file", "edit_file", "glob", "grep"})
_MATCH_FLAGS: Final = wcglob.GLOBSTAR | wcglob.BRACE | wcglob.DOTGLOB
_RULE_META: Final = frozenset("*?[]{}!%")
_SERVER_WRITTEN_NAMES: Final = frozenset({".previews"})


@dataclass(frozen=True, slots=True)
class UnsafeFilesystemPath(ValueError):
    """A model-supplied virtual path that cannot be safely interpreted."""


def canonicalize_virtual_path(raw_path: str) -> str:
    """Return one unambiguous absolute POSIX path or fail closed."""

    has_control = any(ord(character) < 32 or ord(character) == 127 for character in raw_path)
    if (
        not raw_path
        or not raw_path.startswith("/")
        or has_control
        or ":" in raw_path
        or "%" in raw_path
    ):
        raise UnsafeFilesystemPath
    if "\\" in raw_path:
        raise UnsafeFilesystemPath
    parts = raw_path.split("/")[1:]
    if any(part in {"", ".", ".."} for part in parts[:-1]):
        raise UnsafeFilesystemPath
    if parts and parts[-1] in {".", ".."}:
        raise UnsafeFilesystemPath
    return raw_path.rstrip("/") or "/"


def _validate_rule_segment(segment: str) -> str:
    has_control = any(ord(character) < 32 or ord(character) == 127 for character in segment)
    if (
        not segment
        or segment in {".", ".."}
        or "/" in segment
        or "\\" in segment
        or ":" in segment
        or has_control
        or any(character in _RULE_META for character in segment)
    ):
        raise ValueError("filesystem scope contains an unsafe path segment")
    return segment


def validate_search_pattern(pattern: str | None) -> None:
    """Reject search selectors that can hide alternate path syntax."""

    if pattern is None:
        return
    has_control = any(ord(character) < 32 or ord(character) == 127 for character in pattern)
    if "%" in pattern or "\\" in pattern or has_control:
        raise UnsafeFilesystemPath
    if any(part == ".." for part in pattern.split("/")):
        raise UnsafeFilesystemPath


def calculate_filesystem_access(
    permissions: list[FilesystemPermission],
    operation: FilesystemOperation,
    raw_path: str,
) -> tuple[FilesystemAccess, str]:
    """Canonicalize once and resolve the first matching ordered rule."""

    path = canonicalize_virtual_path(raw_path)
    if operation == "write" and not _SERVER_WRITTEN_NAMES.isdisjoint(
        part.casefold() for part in path.split("/")
    ):
        return "deny", path
    for rule in permissions:
        if operation not in rule.operations:
            continue
        if any(wcglob.globmatch(path, pattern, flags=_MATCH_FLAGS) for pattern in rule.paths):
            return rule.mode, path
    return "deny", path


def _path_and_descendants(path: str) -> list[str]:
    normalized = "/" + path.strip("/")
    return [normalized, f"{normalized}/", f"{normalized}/**"]


def _skill_copy_paths(path: str) -> list[str]:
    """A selected skill copy without its top-level dot entries.

    ``execute_in_skill`` runs scripts with ``HOME`` set to the copy, so what a script or its
    client library caches under ``~`` (``.netrc``, ``.config/<tool>/``) lands there, with tokens
    derived from the skill's credential that run-secret masking does not know. Those entries
    fall through to the ``/runtime`` deny; dot entries deeper in the package stay readable.
    """

    normalized = "/" + path.strip("/")
    return [normalized, f"{normalized}/", f"{normalized}/[!.]*", f"{normalized}/[!.]*/**"]


def _protected_tree(path: str) -> FilesystemPermission:
    return FilesystemPermission(
        operations=["read", "write"],
        paths=_path_and_descendants(path),
        mode="deny",
    )


def add_scoped_offload_permissions(
    permissions: list[FilesystemPermission],
    artifacts_root: str,
    include_history: bool = True,
) -> list[FilesystemPermission]:
    """Allow exact actor-scoped Deep Agents history and spill references."""

    root = canonicalize_virtual_path(artifacts_root)
    for segment in root.strip("/").split("/"):
        _validate_rule_segment(segment)
    directories = (
        ["conversation_history", "large_tool_results"]
        if include_history
        else ["large_tool_results"]
    )
    scoped = [
        FilesystemPermission(
            operations=["read"],
            paths=_path_and_descendants(f"{root}/{directory}"),
            mode="allow",
        )
        for directory in directories
    ]
    return [*scoped, *permissions]


def build_filesystem_permissions(
    *,
    thread_id: str,
    agent_id: str | None,
    user_id: str | None,
    selected_skill_slugs: list[str],
    agent_runtime_name: str | None = None,
    draft_workspace_path: str | None = None,
    agent_memory_file: bool = True,
) -> list[FilesystemPermission]:
    """Build ordered DeepAgents filesystem rules for one runtime invocation.

    DeepAgents evaluates permission rules in declaration order and allows
    unmatched paths. We allow the current scoped runtime surfaces first, then
    deny every protected shared tree so one agent cannot browse another
    agent's skills, memory, or conversation outputs through built-in file tools.

    ``draft_workspace_path``: 스킬 빌더 세션의 쓰기 가능 드래프트 마운트
    (ADR-018 상대경로, 예: ``skill-drafts/<session_id>``). allow 규칙이
    ``/skill-drafts/**`` deny **앞에** 와야 한다 — first-match-wins라 순서가
    곧 보안이다 (스펙 AD-2/§6-1).

    ``agent_memory_file=False`` (F-09, 11.8: ``agent`` enforced) drops the
    ``AGENTS.md`` allow rule, so the ``/agents`` deny covers it: the memo reaches the run
    only as prompt reference, and changes go through editors or memo proposals.
    """

    if agent_id and not user_id:
        raise ValueError("user_id is required when building agent-scoped filesystem permissions")

    _validate_rule_segment(thread_id)
    if agent_id:
        _validate_rule_segment(agent_id)
    if agent_runtime_name:
        _validate_rule_segment(agent_runtime_name)
    for slug in selected_skill_slugs:
        _validate_rule_segment(slug)

    permissions: list[FilesystemPermission] = []
    skill_base = (
        f"/runtime/{thread_id}/agents/{agent_runtime_name}/skills"
        if agent_runtime_name
        else f"/runtime/{thread_id}/skills"
    )

    for slug in selected_skill_slugs:
        permissions.append(
            FilesystemPermission(
                operations=["read"],
                paths=_skill_copy_paths(f"{skill_base}/{slug}"),
                mode="allow",
            )
        )

    if not draft_workspace_path:
        permissions.append(
            FilesystemPermission(
                operations=["read", "write"],
                paths=_path_and_descendants(f"/conversations/{thread_id}"),
                mode="allow",
            )
        )

    if agent_id and agent_memory_file:
        permissions.append(
            FilesystemPermission(
                operations=["read"],
                paths=[f"/agents/{agent_id}/AGENTS.md"],
                mode="allow",
            )
        )

    if draft_workspace_path:
        stripped = draft_workspace_path.strip("/")
        if not stripped or not stripped.startswith("skill-drafts/"):
            raise ValueError(
                f"draft_workspace_path must live under skill-drafts/: {draft_workspace_path!r}"
            )
        for segment in stripped.split("/"):
            _validate_rule_segment(segment)
        permissions.append(
            FilesystemPermission(
                operations=["read", "write"],
                paths=_path_and_descendants(f"/{stripped}"),
                mode="allow",
            )
        )

    permissions.extend(
        [
            _protected_tree("/skills"),
            _protected_tree("/agents"),
            _protected_tree("/runtime"),
            _protected_tree("/conversations"),
            _protected_tree("/skill-drafts"),
            _protected_tree("/uploads"),
            _protected_tree("/artifacts"),
            _protected_tree("/.moldy-offload"),
            FilesystemPermission(
                operations=["read", "write"],
                paths=["/**"],
                mode="deny",
            ),
        ]
    )
    return permissions


__all__ = [
    "UnsafeFilesystemPath",
    "add_scoped_offload_permissions",
    "build_filesystem_permissions",
    "calculate_filesystem_access",
    "canonicalize_virtual_path",
    "validate_search_pattern",
]
