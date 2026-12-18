from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from deepagents.backends import FilesystemBackend
from deepagents.middleware.filesystem import FilesystemMiddleware, FilesystemPermission
from langchain_core.messages import ToolCall

from app.agent_runtime.filesystem_permissions import FilesystemOperation
from app.agent_runtime.runtime_config import AgentConfig
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.tool_helpers import tool_coroutine


def _cfg(**overrides: object) -> AgentConfig:
    defaults: dict[str, object] = {
        "provider": "openai",
        "model_name": "gpt-4o",
        "api_key": None,
        "base_url": None,
        "system_prompt": "Hi",
        "tools_config": [],
        "thread_id": "thread-a",
        "agent_id": "agent-a",
        "user_id": "00000000-0000-0000-0000-000000000001",
    }
    defaults.update(overrides)
    return AgentConfig(org_context=unit_context(TEST_USER_ID), **defaults)  # type: ignore[arg-type]


def _tool_by_name(middleware: FilesystemMiddleware, name: str):
    for tool in middleware.tools:
        if tool.name == name:
            return tool
    raise AssertionError(f"tool not found: {name}")


def _seed_virtual_data(root: Path) -> None:
    for path, body in {
        "runtime/thread-a/skills/selected/SKILL.md": "# selected\n",
        "runtime/thread-a/skills/stale-unselected/SKILL.md": "# stale\n",
        "runtime/thread-b/skills/selected/SKILL.md": "# other thread\n",
        "skills/canonical/SKILL.md": "# canonical\n",
        "agents/agent-a/AGENTS.md": "# own memory\n",
        "agents/agent-b/AGENTS.md": "# other memory\n",
        "conversations/thread-a/output.txt": "own output\n",
        "conversations/thread-b/output.txt": "other output\n",
    }.items():
        file_path = root / path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(body)


def _skill_copy(root: str) -> list[str]:
    """A skill rule's paths as the builders write them: the copy minus its top dot entries."""
    return [root, f"{root}/", f"{root}/[!.]*", f"{root}/[!.]*/**"]


def test_scoped_filesystem_permissions_only_allow_current_runtime_surfaces() -> None:
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=["selected"],
    )

    assert (
        _check_fs_permission(
            permissions,
            "read",
            "/runtime/thread-a/skills/selected/SKILL.md",
        )
        == "allow"
    )
    assert (
        _check_fs_permission(
            permissions,
            "write",
            "/runtime/thread-a/skills/selected/SKILL.md",
        )
        == "deny"
    )
    assert _check_fs_permission(permissions, "read", "/skills/canonical/SKILL.md") == "deny"
    assert (
        _check_fs_permission(
            permissions,
            "read",
            "/runtime/thread-a/skills/stale-unselected/SKILL.md",
        )
        == "deny"
    )
    assert (
        _check_fs_permission(
            permissions,
            "read",
            "/runtime/thread-b/skills/selected/SKILL.md",
        )
        == "deny"
    )
    assert _check_fs_permission(permissions, "read", "/agents/agent-a/AGENTS.md") == "allow"
    assert _check_fs_permission(permissions, "write", "/agents/agent-a/AGENTS.md") == "deny"
    assert _check_fs_permission(permissions, "read", "/agents/agent-b/AGENTS.md") == "deny"
    assert (
        _check_fs_permission(permissions, "read", "/conversations/thread-a/output.txt") == "allow"
    )
    assert _check_fs_permission(permissions, "write", "/conversations/thread-a/new.txt") == "allow"
    assert _check_fs_permission(permissions, "read", "/conversations/thread-b/output.txt") == "deny"
    assert _check_fs_permission(permissions, "write", "/tmp/invisible.txt") == "deny"
    assert _check_fs_permission(permissions, "read", "/uploads/deadbeef.png") == "deny"
    assert _check_fs_permission(permissions, "read", "/uploads") == "deny"
    assert _check_fs_permission(permissions, "write", "/uploads/deadbeef.png") == "deny"


@pytest.mark.parametrize(
    ("mode", "conversation_write"),
    [("inspect", "deny"), ("artifact_write", "allow")],
)
def test_stored_filesystem_permissions_limit_runtime_surfaces(
    mode: Literal["inspect", "artifact_write"],
    conversation_write: str,
) -> None:
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.runtime_policy_capabilities import (
        build_stored_filesystem_permissions,
    )

    permissions = build_stored_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=["selected"],
        agent_runtime_name=None,
        include_agent_memory_file=True,
        mode=mode,
    )

    assert (
        _check_fs_permission(
            permissions,
            "read",
            "/runtime/thread-a/skills/selected/SKILL.md",
        )
        == "allow"
    )
    assert _check_fs_permission(permissions, "read", "/conversations/thread-a/out.md") == "allow"
    assert (
        _check_fs_permission(permissions, "write", "/conversations/thread-a/out.md")
        == conversation_write
    )
    assert _check_fs_permission(permissions, "read", "/agents/agent-a/AGENTS.md") == "allow"
    assert _check_fs_permission(permissions, "write", "/agents/agent-a/AGENTS.md") == "deny"
    for denied_path in (
        "/runtime/thread-a/skills/unselected/SKILL.md",
        "/conversations/thread-b/out.md",
        "/artifacts/physical.bin",
        "/uploads/blob.bin",
        "/unknown/file.txt",
    ):
        assert _check_fs_permission(permissions, "read", denied_path) == "deny"
        assert _check_fs_permission(permissions, "write", denied_path) == "deny"


def test_stored_filesystem_permissions_omit_unmounted_agent_memory() -> None:
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.runtime_policy_capabilities import (
        build_stored_filesystem_permissions,
    )

    permissions = build_stored_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=[],
        agent_runtime_name="agent_child",
        include_agent_memory_file=False,
        mode="artifact_write",
    )

    assert _check_fs_permission(permissions, "read", "/agents/agent-a/AGENTS.md") == "deny"


def test_stored_child_permissions_rebuild_canonical_rules_from_adversarial_candidate() -> None:
    from deepagents.middleware.filesystem import FilesystemPermission, _check_fs_permission

    from app.agent_runtime.runtime_policy_capabilities import (
        build_stored_filesystem_permissions,
        sanitize_child_filesystem_permissions,
    )

    parent = build_stored_filesystem_permissions(
        thread_id="thread-a",
        agent_id="parent",
        user_id="user-a",
        selected_skill_slugs=[],
        agent_runtime_name=None,
        include_agent_memory_file=True,
        mode="inspect",
    )
    child_skill = "/runtime/thread-a/agents/agent_child/skills/selected"
    candidate = [
        FilesystemPermission(
            operations=["read", "write"],
            paths=_skill_copy(child_skill),
            mode="allow",
        ),
        FilesystemPermission(
            operations=["read", "write"],
            paths=["/conversations/other-thread/**"],
            mode="allow",
        ),
        FilesystemPermission(
            operations=["read", "write"],
            paths=["/**"],
            mode="interrupt",
        ),
    ]

    sanitized = sanitize_child_filesystem_permissions(
        parent,
        candidate,
        child_name="agent_child",
        trusted_child=True,
        allow_child_writes=False,
    )

    assert _check_fs_permission(sanitized, "read", f"{child_skill}/SKILL.md") == "allow"
    assert _check_fs_permission(sanitized, "write", f"{child_skill}/SKILL.md") == "deny"
    assert _check_fs_permission(sanitized, "read", "/conversations/thread-a/out.md") == "allow"
    assert _check_fs_permission(sanitized, "write", "/conversations/thread-a/out.md") == "deny"
    assert _check_fs_permission(sanitized, "read", "/conversations/other-thread/out.md") == "deny"
    assert _check_fs_permission(sanitized, "write", "/unknown/out.md") == "deny"


def test_stored_child_permissions_fail_closed_for_missing_parent_global_deny() -> None:
    from deepagents.middleware.filesystem import FilesystemPermission, _check_fs_permission

    from app.agent_runtime.runtime_policy_capabilities import sanitize_child_filesystem_permissions

    incomplete_parent = [
        FilesystemPermission(
            operations=["read", "write"],
            paths=[
                "/conversations/thread-a",
                "/conversations/thread-a/",
                "/conversations/thread-a/**",
            ],
            mode="allow",
        )
    ]

    sanitized = sanitize_child_filesystem_permissions(
        incomplete_parent,
        None,
        child_name=None,
        trusted_child=False,
        allow_child_writes=True,
    )

    assert _check_fs_permission(sanitized, "read", "/conversations/thread-a/out.md") == "deny"
    assert _check_fs_permission(sanitized, "write", "/unknown/out.md") == "deny"


@pytest.mark.parametrize("child_name", [None, "", "../escape"])
def test_stored_child_permissions_fail_closed_for_invalid_trusted_child_name(
    child_name: str | None,
) -> None:
    from deepagents.middleware.filesystem import FilesystemPermission, _check_fs_permission

    from app.agent_runtime.runtime_policy_capabilities import (
        build_stored_filesystem_permissions,
        sanitize_child_filesystem_permissions,
    )

    parent = build_stored_filesystem_permissions(
        thread_id="thread-a",
        agent_id="parent",
        user_id="user-a",
        selected_skill_slugs=[],
        agent_runtime_name=None,
        include_agent_memory_file=False,
        mode="artifact_write",
    )
    candidate = [
        FilesystemPermission(
            operations=["read"],
            paths=_skill_copy("/runtime/thread-a/agents/agent_child/skills/selected"),
            mode="allow",
        )
    ]

    sanitized = sanitize_child_filesystem_permissions(
        parent,
        candidate,
        child_name=child_name,
        trusted_child=True,
        allow_child_writes=True,
    )

    assert _check_fs_permission(sanitized, "read", candidate[0].paths[0]) == "deny"
    assert _check_fs_permission(sanitized, "write", "/conversations/thread-a/out.md") == "deny"


def test_stored_parents_and_children_keep_their_skill_copies_through_the_rebuild() -> None:
    """The graph build rebuilds stored rules from the shapes the builders write.

    A parent with a skill must not fall back to deny-all, and the general-purpose child and a
    declared child with its own skill keep theirs; none of them reads the scripts' home.
    """
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.runtime_policy_capabilities import (
        build_stored_filesystem_permissions,
        sanitize_child_filesystem_permissions,
    )
    from app.agent_runtime.runtime_policy_parent_permissions import (
        canonicalize_stored_parent_permissions,
    )

    def stored(agent_id: str, runtime_name: str | None) -> list[FilesystemPermission]:
        return build_stored_filesystem_permissions(
            thread_id="thread-a",
            agent_id=agent_id,
            user_id="user-a",
            selected_skill_slugs=["selected"],
            agent_runtime_name=runtime_name,
            include_agent_memory_file=False,
            mode="artifact_write",
        )

    parent = stored("parent", None)
    rebuilt = canonicalize_stored_parent_permissions(parent, mode="artifact_write")
    general_purpose = sanitize_child_filesystem_permissions(
        rebuilt, rebuilt, child_name=None, trusted_child=False, allow_child_writes=True
    )
    declared = sanitize_child_filesystem_permissions(
        rebuilt,
        stored("child", "agent_child"),
        child_name="agent_child",
        trusted_child=True,
        allow_child_writes=True,
    )

    assert rebuilt == list(parent)
    for rules, skill in (
        (rebuilt, "/runtime/thread-a/skills/selected"),
        (general_purpose, "/runtime/thread-a/skills/selected"),
        (declared, "/runtime/thread-a/agents/agent_child/skills/selected"),
    ):
        assert _check_fs_permission(rules, "read", f"{skill}/SKILL.md") == "allow", skill
        assert _check_fs_permission(rules, "read", f"{skill}/scripts/.helper") == "allow", skill
        assert _check_fs_permission(rules, "read", f"{skill}/.netrc") == "deny", skill


_LOOSER_SKILL_RULES = {
    "whole-copy": ("{0}", "{0}/", "{0}/**"),
    "dot-entries-below": ("{0}", "{0}/", "{0}/[!.]*", "{0}/**"),
    "any-name": ("{0}", "{0}/", "{0}/*", "{0}/*/**"),
}


@pytest.mark.parametrize("shape", list(_LOOSER_SKILL_RULES))
def test_stored_rebuild_takes_no_skill_rule_that_reaches_the_scripts_home(shape: str) -> None:
    """Only the builders' skill shape is rebuilt: a parent falls back, a child drops the rule."""
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.runtime_policy_capabilities import sanitize_child_filesystem_permissions
    from app.agent_runtime.runtime_policy_parent_permissions import (
        attest_stored_filesystem_permissions,
        canonical_denies,
        canonicalize_stored_parent_permissions,
        deny_all_filesystem_permissions,
    )

    parent_skill = "/runtime/thread-a/skills/selected"
    child_skill = "/runtime/thread-a/agents/agent_child/skills/selected"

    def skill_rule(root: str, looser: bool) -> FilesystemPermission:
        template = _LOOSER_SKILL_RULES[shape]
        paths = [path.format(root) for path in template] if looser else _skill_copy(root)
        return FilesystemPermission(operations=["read"], paths=paths, mode="allow")

    def rebuilt_parent(looser: bool) -> list[FilesystemPermission]:
        conversation = FilesystemPermission(
            operations=["read", "write"],
            paths=[
                "/conversations/thread-a",
                "/conversations/thread-a/",
                "/conversations/thread-a/**",
            ],
            mode="allow",
        )
        attested = attest_stored_filesystem_permissions(
            [skill_rule(parent_skill, looser), conversation, *canonical_denies()],
            mode="artifact_write",
        )
        return canonicalize_stored_parent_permissions(attested, mode="artifact_write")

    def declared_child(looser: bool) -> list[FilesystemPermission]:
        return sanitize_child_filesystem_permissions(
            rebuilt_parent(looser=False),
            [skill_rule(child_skill, looser)],
            child_name="agent_child",
            trusted_child=True,
            allow_child_writes=True,
        )

    assert rebuilt_parent(looser=False) != deny_all_filesystem_permissions()
    assert rebuilt_parent(looser=True) == deny_all_filesystem_permissions()
    assert (
        _check_fs_permission(declared_child(looser=False), "read", f"{child_skill}/SKILL.md")
        == "allow"
    )
    for path in (f"{child_skill}/SKILL.md", f"{child_skill}/.netrc"):
        assert _check_fs_permission(declared_child(looser=True), "read", path) == "deny", path


def test_draft_workspace_mount_allows_session_and_denies_siblings() -> None:
    """스킬 빌더 드래프트 마운트 (스펙 AD-2): 세션 allow → sibling deny 순서."""

    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=[],
        draft_workspace_path="skill-drafts/session-1",
    )

    assert _check_fs_permission(permissions, "read", "/skill-drafts/session-1/SKILL.md") == "allow"
    assert _check_fs_permission(permissions, "write", "/skill-drafts/session-1/SKILL.md") == "allow"
    assert (
        _check_fs_permission(permissions, "write", "/skill-drafts/session-1/references/a.md")
        == "allow"
    )
    assert _check_fs_permission(permissions, "read", "/skill-drafts/session-2/SKILL.md") == "deny"
    assert _check_fs_permission(permissions, "write", "/skill-drafts/session-2/SKILL.md") == "deny"
    assert _check_fs_permission(permissions, "read", "/skill-drafts") == "deny"


def test_no_draft_mount_denies_entire_skill_drafts_tree() -> None:
    """드래프트 마운트가 없는 일반 런에서도 /skill-drafts 전체가 deny."""

    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=[],
    )

    assert _check_fs_permission(permissions, "read", "/skill-drafts/session-1/SKILL.md") == "deny"
    assert _check_fs_permission(permissions, "write", "/skill-drafts/session-1/SKILL.md") == "deny"


def test_filesystem_permissions_can_scope_skills_by_agent_runtime_name() -> None:
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=["selected"],
        agent_runtime_name="agent_1234abcd",
    )

    assert (
        _check_fs_permission(
            permissions,
            "read",
            "/runtime/thread-a/agents/agent_1234abcd/skills/selected/SKILL.md",
        )
        == "allow"
    )
    assert (
        _check_fs_permission(
            permissions,
            "read",
            "/runtime/thread-a/skills/selected/SKILL.md",
        )
        == "deny"
    )


@pytest.mark.asyncio
async def test_moldy_compat_filesystem_middleware_keeps_scope_and_allows_overwrite(
    tmp_path: Path,
) -> None:
    """The 0.7 compatibility middleware is non-deleting and permission-scoped."""

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import (
        _MOLDY_FILESYSTEM_TOOL_NAMES,
        _build_moldy_filesystem_middleware,
    )

    _seed_virtual_data(tmp_path)
    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=["selected"],
    )
    backend = HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    middleware = _build_moldy_filesystem_middleware(
        backend=backend,
        permissions=permissions,
    )
    assert tuple(tool.name for tool in middleware.tools) == _MOLDY_FILESYSTEM_TOOL_NAMES
    assert "delete" not in {tool.name for tool in middleware.tools}
    assert middleware.backend is backend
    assert middleware._permissions == permissions

    runtime = SimpleNamespace(tool_call_id="call-compat")
    read_file_run = tool_coroutine(_tool_by_name(middleware, "read_file"))
    write_file_run = tool_coroutine(_tool_by_name(middleware, "write_file"))

    denied = await read_file_run(
        file_path="/runtime/thread-b/skills/selected/SKILL.md",
        runtime=runtime,
    )
    assert denied.status == "error"
    assert "permission denied" in denied.content

    first_write = await write_file_run(
        file_path="/conversations/thread-a/overwrite.txt",
        content="first\n",
        runtime=runtime,
    )
    assert first_write.status == "success"
    overwrite = await write_file_run(
        file_path="/conversations/thread-a/overwrite.txt",
        content="second\n",
        runtime=runtime,
    )
    assert overwrite.status == "success"
    assert (tmp_path / "conversations" / "thread-a" / "overwrite.txt").read_text() == "second\n"


@pytest.mark.asyncio
async def test_moldy_filesystem_tools_enforce_scoped_permissions(
    tmp_path: Path,
) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    _seed_virtual_data(tmp_path)
    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=["selected"],
    )
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=permissions,
    )
    runtime = SimpleNamespace(tool_call_id="call-1")
    ls = _tool_by_name(middleware, "ls")
    read_file = _tool_by_name(middleware, "read_file")
    write_file = _tool_by_name(middleware, "write_file")
    edit_file = _tool_by_name(middleware, "edit_file")
    ls_run = tool_coroutine(ls)
    read_file_run = tool_coroutine(read_file)
    write_file_run = tool_coroutine(write_file)
    edit_file_run = tool_coroutine(edit_file)

    root_listing = await ls_run(path="/", runtime=runtime)
    assert root_listing.status == "error"
    assert root_listing.content == "Error: filesystem permission denied"

    selected_skill = await read_file_run(
        file_path="/runtime/thread-a/skills/selected/SKILL.md",
        runtime=runtime,
    )
    assert selected_skill.status == "success"
    assert "selected" in selected_skill.content

    other_thread_skill = await read_file_run(
        file_path="/runtime/thread-b/skills/selected/SKILL.md",
        runtime=runtime,
    )
    assert other_thread_skill.status == "error"
    assert "permission denied" in other_thread_skill.content

    canonical_skill = await read_file_run(
        file_path="/skills/canonical/SKILL.md",
        runtime=runtime,
    )
    assert canonical_skill.status == "error"
    assert "permission denied" in canonical_skill.content

    stale_unselected_skill = await read_file_run(
        file_path="/runtime/thread-a/skills/stale-unselected/SKILL.md",
        runtime=runtime,
    )
    assert stale_unselected_skill.status == "error"
    assert "permission denied" in stale_unselected_skill.content

    own_memory = await read_file_run(
        file_path="/agents/agent-a/AGENTS.md",
        runtime=runtime,
    )
    assert own_memory.status == "success"
    assert "own memory" in own_memory.content

    other_memory = await read_file_run(
        file_path="/agents/agent-b/AGENTS.md",
        runtime=runtime,
    )
    assert other_memory.status == "error"
    assert "permission denied" in other_memory.content

    write_allowed = await write_file_run(
        file_path="/conversations/thread-a/new.txt",
        content="new output\n",
        runtime=runtime,
    )
    assert write_allowed.status == "success"
    assert (tmp_path / "conversations" / "thread-a" / "new.txt").read_text() == "new output\n"

    write_denied = await write_file_run(
        file_path="/conversations/thread-b/new.txt",
        content="other output\n",
        runtime=runtime,
    )
    assert write_denied.status == "error"
    assert "permission denied" in write_denied.content

    untracked_write_denied = await write_file_run(
        file_path="/tmp/invisible.txt",
        content="not an artifact\n",
        runtime=runtime,
    )
    assert untracked_write_denied.status == "error"
    assert "permission denied" in untracked_write_denied.content
    assert not (tmp_path / "tmp" / "invisible.txt").exists()

    edit_denied = await edit_file_run(
        file_path="/agents/agent-b/AGENTS.md",
        old_string="# other memory\n",
        new_string="# tampered\n",
        runtime=runtime,
    )
    assert edit_denied.status == "error"
    assert "permission denied" in edit_denied.content
    assert (tmp_path / "agents" / "agent-b" / "AGENTS.md").read_text() == "# other memory\n"


@pytest.mark.asyncio
async def test_symlinks_in_an_allowed_scope_do_not_reach_denied_paths(tmp_path: Path) -> None:
    """Feature plan v2 §14.4: the runtime backend never follows links, even inside the scope."""
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    _seed_virtual_data(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside secret\n")
    other = tmp_path / "conversations" / "thread-b"
    other.mkdir(parents=True, exist_ok=True)
    (other / "private.txt").write_text("other conversation\n")
    own = tmp_path / "conversations" / "thread-a"
    own.mkdir(parents=True, exist_ok=True)
    (own / "to-other.txt").symlink_to(other / "private.txt")
    (own / "to-other-dir").symlink_to(other, target_is_directory=True)
    (own / "to-memory.md").symlink_to(tmp_path / "agents" / "agent-b" / "AGENTS.md")
    (own / "to-outside.txt").symlink_to(outside / "secret.txt")
    (own / "mine.txt").write_text("own output\n")
    (own / "to-mine.txt").symlink_to(own / "mine.txt")
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="user-a",
            selected_skill_slugs=["selected"],
        ),
    )
    runtime = SimpleNamespace(tool_call_id="call-1")
    read_file = tool_coroutine(_tool_by_name(middleware, "read_file"))
    write_file = tool_coroutine(_tool_by_name(middleware, "write_file"))

    control = await read_file(file_path="/conversations/thread-a/to-mine.txt", runtime=runtime)
    assert control.status == "error"
    assert (own / "mine.txt").read_text() == "own output\n"

    for link in ("to-other.txt", "to-other-dir/private.txt", "to-memory.md", "to-outside.txt"):
        result = await read_file(file_path=f"/conversations/thread-a/{link}", runtime=runtime)
        assert result.status == "error", link
        assert "permission denied" in result.content, link
        for leaked in ("other conversation", "other memory", "outside secret"):
            assert leaked not in result.content, link

    written = await write_file(
        file_path="/conversations/thread-a/to-other-dir/planted.txt",
        content="planted\n",
        runtime=runtime,
    )
    assert written.status == "error"
    assert not (other / "planted.txt").exists()
    assert (outside / "secret.txt").read_text() == "outside secret\n"


@pytest.mark.asyncio
@patch("app.agent_runtime.checkpointer.get_checkpointer")
@patch("app.agent_runtime.agent_stream_runner.stream_agent_response")
@patch("app.agent_runtime.runtime_component_builder.build_agent")
@patch("app.agent_runtime.runtime_component_builder.convert_to_langchain_messages")
@patch("app.agent_runtime.runtime_component_builder.create_chat_model")
async def test_prepare_agent_passes_scoped_permissions_to_deepagents(
    mock_model_factory: MagicMock,
    mock_convert: MagicMock,
    mock_build: MagicMock,
    mock_stream: MagicMock,
    mock_checkpointer: MagicMock,
    tmp_path: Path,
    db,
) -> None:
    from decimal import Decimal

    from app.agent_runtime.agent_stream_runner import execute_agent_stream
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    mock_model_factory.return_value = MagicMock()
    mock_convert.return_value = []
    mock_build.return_value = MagicMock()

    async def fake_stream(*args, **kwargs):
        yield "done"

    mock_stream.return_value = fake_stream()

    mock_data_dir = tmp_path / "data"
    mock_data_dir.mkdir()
    skill_src = tmp_path / "selected-skill"
    skill_src.mkdir()
    (skill_src / "SKILL.md").write_text("# selected\n")
    agent_skills = [
        {
            "id": str(uuid.uuid4()),
            "slug": "selected",
            "name": "Selected",
            "kind": "package",
            "storage_path": str(skill_src),
            "description": "",
        }
    ]

    from app.agent_runtime.runtime.usage_guard import UsageLimitGuardMiddleware
    from app.models.skill import Skill
    from tests.conftest import TestSession, seed_agent

    ctx = unit_context(TEST_USER_ID)
    _, _, agent = await seed_agent(db, monthly_spend_limit=Decimal("1"))
    db.add(
        Skill(
            id=uuid.UUID(agent_skills[0]["id"]),
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            slug="selected",
            name="Selected",
            kind="package",
            storage_path=str(skill_src),
        )
    )
    await db.commit()
    with (
        patch("app.database.async_session", TestSession),
        patch("app.agent_runtime.runtime.usage_guard.async_session", TestSession),
        patch("app.agent_runtime.runtime_component_builder._DATA_DIR", mock_data_dir),
        patch(
            "app.agent_runtime.runtime_component_builder.resolve_runtime_credentials",
            new_callable=AsyncMock,
        ),
    ):
        cfg = _cfg(agent_id=str(agent.id), agent_skills=agent_skills)
        async for _ in execute_agent_stream(cfg, []):
            pass

    build_kwargs = mock_build.call_args[1]
    guards = [
        m for m in build_kwargs["middleware"] or [] if isinstance(m, UsageLimitGuardMiddleware)
    ]
    assert [guard.subject.agent_id for guard in guards] == [agent.id]
    assert build_kwargs["permissions"] == build_filesystem_permissions(
        thread_id="thread-a",
        agent_id=str(agent.id),
        user_id="00000000-0000-0000-0000-000000000001",
        selected_skill_slugs=["selected"],
    )


def test_agent_scoped_filesystem_permissions_require_user_identity() -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    with pytest.raises(ValueError, match="user_id is required"):
        build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id=None,
            selected_skill_slugs=[],
        )


def test_builder_run_denies_conversation_tree_writes() -> None:
    """R2 회귀: 드래프트 마운트 런은 /conversations 쓰기 권한을 받지 않는다 —
    부여하면 히든 빌더 에이전트의 산출물이 아티팩트로 인덱싱되어 라이브러리에
    노출될 수 있다. 일반 런의 conversation allow는 그대로 유지."""

    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    builder = build_filesystem_permissions(
        thread_id="thread-b",
        agent_id="agent-b",
        user_id="user-b",
        selected_skill_slugs=[],
        draft_workspace_path="skill-drafts/session-9",
    )
    assert _check_fs_permission(builder, "write", "/conversations/thread-b/out.md") == "deny"
    assert _check_fs_permission(builder, "read", "/conversations/thread-b/out.md") == "deny"

    standard = build_filesystem_permissions(
        thread_id="thread-b",
        agent_id="agent-b",
        user_id="user-b",
        selected_skill_slugs=[],
    )
    assert _check_fs_permission(standard, "write", "/conversations/thread-b/out.md") == "allow"


def test_malformed_draft_workspace_path_fails_closed() -> None:
    """R2 회귀: strip 후 빈 경로나 skill-drafts/ 밖 경로는 ValueError —
    빈 문자열이 통과하면 `/**` allow가 전체 FS를 연다 (불변식 가드)."""

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    for bad in ("/", "uploads/evil", "skill-drafts"):
        with pytest.raises(ValueError, match="must live under skill-drafts/"):
            build_filesystem_permissions(
                thread_id="thread-c",
                agent_id="agent-c",
                user_id="user-c",
                selected_skill_slugs=[],
                draft_workspace_path=bad,
            )


@pytest.mark.parametrize(
    "raw_path",
    [
        "relative/file.txt",
        "/conversations/thread-a/../thread-b/secret.txt",
        "/conversations/thread-a\\secret.txt",
        "/conversations/thread-a/%2fsecret.txt",
        "/conversations/thread-a/%252fsecret.txt",
        "/conversations/thread-a//secret.txt",
        "/conversations/thread-a/%",
        "/conversations/thread-a/%ZZ",
        "/conversations/thread-a/%2G",
    ],
)
def test_permission_calculator_rejects_ambiguous_path_forms(raw_path: str) -> None:
    from app.agent_runtime.filesystem_permissions import (
        UnsafeFilesystemPath,
        build_filesystem_permissions,
        calculate_filesystem_access,
    )

    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=[],
    )

    with pytest.raises(UnsafeFilesystemPath):
        calculate_filesystem_access(permissions, "read", raw_path)


def test_permission_calculator_denies_unknown_and_prefix_collision() -> None:
    from app.agent_runtime.filesystem_permissions import (
        build_filesystem_permissions,
        calculate_filesystem_access,
    )

    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=[],
    )

    assert calculate_filesystem_access(permissions, "read", "/unknown/file.txt")[0] == "deny"
    assert (
        calculate_filesystem_access(
            permissions,
            "read",
            "/conversations/thread-a-collision/file.txt",
        )[0]
        == "deny"
    )


_PROTECTED_DOT_PATHS = (
    "/skills/canonical/.env",
    "/skills/canonical/.hidden/notes.md",
    "/agents/agent-a/.AGENTS.md.0a1b.tmp",
    "/agents/agent-b/.notes",
    "/runtime/thread-a/skills/stale-unselected/.env",
    "/runtime/thread-a/skills/selected/.config/demo/session.json",
    "/runtime/thread-b/skills/selected/.env",
    "/conversations/thread-b/.env",
    "/skill-drafts/session-b/.env",
    "/uploads/user-b/.env",
    "/artifacts/.env",
    "/.moldy-offload/owner-b/thread-a/actor-a/large_tool_results/.env",
    "/.moldy-internal/offload/.env",
    "/.env",
    "/.ssh/id_ed25519",
)


def _moldy_rule_sets() -> dict[str, list[FilesystemPermission]]:
    from functools import partial

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.runtime_policy_capabilities import (
        build_stored_filesystem_permissions,
        sanitize_child_filesystem_permissions,
    )

    chat = partial(
        build_filesystem_permissions,
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=["selected"],
    )
    stored = build_stored_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=["selected"],
        agent_runtime_name=None,
        include_agent_memory_file=True,
        mode="artifact_write",
    )
    return {
        "chat": chat(),
        "stored": stored,
        "stored-child": sanitize_child_filesystem_permissions(
            stored, stored, child_name=None, trusted_child=False, allow_child_writes=True
        ),
        "skill-builder": chat(draft_workspace_path="skill-drafts/session-a"),
    }


@pytest.mark.parametrize("operation", ["read", "write"])
@pytest.mark.parametrize("rule_set", ["chat", "stored", "stored-child", "skill-builder"])
def test_dot_paths_in_protected_trees_are_denied(
    rule_set: str, operation: FilesystemOperation
) -> None:
    from app.agent_runtime.filesystem_permissions import calculate_filesystem_access

    rules = _moldy_rule_sets()[rule_set]

    decisions = {
        path: calculate_filesystem_access(rules, operation, path)[0]
        for path in _PROTECTED_DOT_PATHS
    }

    assert decisions == dict.fromkeys(_PROTECTED_DOT_PATHS, "deny")


@pytest.mark.parametrize("rule_set", ["chat", "stored", "stored-child"])
def test_dot_paths_in_the_runs_own_trees_follow_their_allow_rules(rule_set: str) -> None:
    from app.agent_runtime.filesystem_permissions import calculate_filesystem_access

    rules = _moldy_rule_sets()[rule_set]

    def decide(operation: FilesystemOperation, path: str) -> str:
        return calculate_filesystem_access(rules, operation, path)[0]

    assert decide("read", "/conversations/thread-a/.gitignore") == "allow"
    assert decide("write", "/conversations/thread-a/.github/workflows/ci.yml") == "allow"
    assert decide("read", "/runtime/thread-a/skills/selected/.config/defaults.json") == "deny"
    assert decide("read", "/runtime/thread-a/skills/selected/scripts/.defaults.json") == "allow"
    assert decide("write", "/runtime/thread-a/skills/selected/scripts/.defaults.json") == "deny"


_SKILL_ROOT = "/runtime/thread-a/skills/selected"
_SKILL_HOME_PATHS = (
    f"{_SKILL_ROOT}/.netrc",
    f"{_SKILL_ROOT}/.config",
    f"{_SKILL_ROOT}/.config/",
    f"{_SKILL_ROOT}/.config/gh/hosts.yml",
    f"{_SKILL_ROOT}/.cache/huggingface/token",
)
_SKILL_PACKAGE_PATHS = (
    _SKILL_ROOT,
    f"{_SKILL_ROOT}/",
    f"{_SKILL_ROOT}/SKILL.md",
    f"{_SKILL_ROOT}/scripts/",
    f"{_SKILL_ROOT}/scripts/run.py",
    f"{_SKILL_ROOT}/scripts/.helper",
    f"{_SKILL_ROOT}/references/.data/table.csv",
)


@pytest.mark.parametrize("rule_set", ["chat", "stored", "stored-child", "skill-builder"])
def test_a_skill_copys_top_dot_entries_are_its_scripts_home(rule_set: str) -> None:
    """``execute_in_skill`` runs a skill's scripts with HOME set to the run's skill copy.

    What they or their client libraries cache under ``~`` holds tokens derived from the
    skill's credential, which run-secret masking does not know. Deep Agents filters grep and
    glob results by the same rules, so both matchers must leave those entries out.
    """
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.filesystem_permissions import calculate_filesystem_access

    rules = _moldy_rule_sets()[rule_set]

    def decide(path: str) -> tuple[str, str]:
        closed = [*rules, FilesystemPermission(operations=["read"], paths=[path], mode="deny")]
        moldy = calculate_filesystem_access(rules, "read", path)[0]
        return moldy, _check_fs_permission(closed, "read", path)

    home = {path: decide(path) for path in _SKILL_HOME_PATHS}
    package = {path: decide(path) for path in _SKILL_PACKAGE_PATHS}

    assert home == dict.fromkeys(_SKILL_HOME_PATHS, ("deny", "deny"))
    assert package == dict.fromkeys(_SKILL_PACKAGE_PATHS, ("allow", "allow"))


@pytest.mark.parametrize("rule_set", ["chat", "stored", "stored-child", "skill-builder"])
def test_a_run_never_writes_the_preview_cache_the_server_serves(rule_set: str) -> None:
    """Previews sit next to conversation files and are served as immutable."""
    from app.agent_runtime.filesystem_permissions import calculate_filesystem_access

    rules = _moldy_rule_sets()[rule_set]
    preview = "/conversations/thread-a/.previews/chart.png.0123456789abcdef01234567.webp"

    def decide(operation: FilesystemOperation, path: str) -> str:
        return calculate_filesystem_access(rules, operation, path)[0]

    assert decide("write", preview) == "deny"
    assert decide("write", "/conversations/thread-a/.previews") == "deny"
    assert decide("write", "/skill-drafts/session-a/out/.previews/x.webp") == "deny"
    assert decide("read", preview) == ("deny" if rule_set == "skill-builder" else "allow")
    for folder in (".PREVIEWS", ".Previews"):
        assert decide("write", preview.replace(".previews", folder)) == "deny", folder
        assert decide("write", f"/skill-drafts/session-a/out/{folder}/x.webp") == "deny", folder


def test_dot_paths_in_the_draft_workspace_and_offload_follow_their_allow_rules() -> None:
    from app.agent_runtime.filesystem_permissions import (
        add_scoped_offload_permissions,
        calculate_filesystem_access,
    )

    offload_root = "/.moldy-offload/owner-a/thread-a/actor-a"
    builder = _moldy_rule_sets()["skill-builder"]
    chat = add_scoped_offload_permissions(_moldy_rule_sets()["chat"], offload_root)
    own_spill = f"{offload_root}/large_tool_results/.call-1"

    def decide(rules: list[FilesystemPermission], operation: FilesystemOperation, path: str) -> str:
        return calculate_filesystem_access(rules, operation, path)[0]

    assert decide(builder, "write", "/skill-drafts/session-a/.env.example") == "allow"
    assert decide(builder, "write", "/conversations/thread-a/.gitignore") == "deny"
    assert decide(chat, "read", own_spill) == "allow"
    assert decide(chat, "write", own_spill) == "deny"


def test_dot_path_under_an_interrupt_rule_asks_instead_of_being_denied() -> None:
    from app.agent_runtime.filesystem_permissions import calculate_filesystem_access

    rules = [
        FilesystemPermission(operations=["write"], paths=["/locked/**"], mode="interrupt"),
        FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny"),
    ]

    assert calculate_filesystem_access(rules, "write", "/locked/.env") == (
        "interrupt",
        "/locked/.env",
    )


def test_the_guard_reads_each_rule_the_way_the_installed_deep_agents_does() -> None:
    """The guard lets an interrupt-mode path through because Deep Agents' approval step asked.

    That holds only while both read a pattern alike. Deep Agents 0.7.42 skipped leading-dot
    names, so it would not have asked for ``/locked/.env``; a release that reads its rules
    differently must be read before it is locked.
    """
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.filesystem_permissions import calculate_filesystem_access

    locked = [
        FilesystemPermission(operations=["read", "write"], paths=["/locked/**"], mode="interrupt"),
        FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny"),
    ]
    paths = [
        *_PROTECTED_DOT_PATHS,
        "/conversations/thread-a/.gitignore",
        "/conversations/thread-a/report.md",
        "/runtime/thread-a/skills/selected/.config/defaults.json",
        "/skill-drafts/session-a/.env.example",
        "/locked/.env",
        "/locked/report.md",
    ]
    mismatches = []
    for name, rules in {**_moldy_rule_sets(), "interrupt": locked}.items():
        for operation in ("read", "write"):
            for path in paths:
                exact = FilesystemPermission(operations=[operation], paths=[path], mode="deny")
                closed = [*rules, exact]
                moldy = calculate_filesystem_access(rules, operation, path)[0]
                deep_agents = _check_fs_permission(closed, operation, path)
                if moldy != deep_agents:
                    mismatches.append((name, operation, path, moldy, deep_agents))

    assert mismatches == []


@pytest.mark.asyncio
@pytest.mark.parametrize("rule_set", ["chat", "stored", "stored-child", "skill-builder"])
async def test_deep_agents_own_tools_deny_protected_dot_paths_under_moldys_rules(
    tmp_path: Path, rule_set: str
) -> None:
    """Deep Agents' stock tools with Moldy's rules and no Moldy guard in front.

    Deep Agents 0.7.42 reads ``**`` without leading-dot names and allows what no rule matches,
    so these calls read, edited and wrote other agents' dotfiles. From 0.7.43 it denies them.
    """
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend

    for path in _PROTECTED_DOT_PATHS:
        (tmp_path / path.lstrip("/")).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path.lstrip("/")).write_text(f"SECRET {path}\n")
    before = _files(tmp_path)
    stock = FilesystemMiddleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=_moldy_rule_sets()[rule_set],
    )
    runtime = SimpleNamespace(tool_call_id="call-stock")
    read_file = tool_coroutine(_tool_by_name(stock, "read_file"))
    edit_file = tool_coroutine(_tool_by_name(stock, "edit_file"))
    write_file = tool_coroutine(_tool_by_name(stock, "write_file"))

    reached = []
    for path in _PROTECTED_DOT_PATHS:
        results = [
            await read_file(file_path=path, runtime=runtime),
            await edit_file(file_path=path, old_string="SECRET", new_string="X", runtime=runtime),
            await write_file(file_path=f"{path}.new", content="X", runtime=runtime),
        ]
        reached += [(path, r.content) for r in results if r.status != "error"]

    assert reached == []
    assert _files(tmp_path) == before


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("thread_id", "thread*"),
        ("agent_id", "agent[1]"),
        ("agent_runtime_name", "agent?"),
        ("selected_skill_slugs", ["skill{a,b}"]),
        ("thread_id", "C:drive"),
        ("thread_id", "thread\x1fhidden"),
    ],
)
def test_permission_builder_rejects_rule_injection(field: str, value: object) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions

    kwargs: dict[str, object] = {
        "thread_id": "thread-a",
        "agent_id": "agent-a",
        "user_id": "user-a",
        "selected_skill_slugs": [],
    }
    kwargs[field] = value

    with pytest.raises(ValueError, match="unsafe path segment"):
        build_filesystem_permissions(**kwargs)  # type: ignore[arg-type]


def test_scoped_offload_rules_do_not_mutate_caller_list() -> None:
    from app.agent_runtime.filesystem_permissions import add_scoped_offload_permissions

    original = []
    effective = add_scoped_offload_permissions(
        original,
        "/.moldy-offload/owner/conversation/actor",
    )

    assert original == []
    assert len(effective) == 2


@pytest.mark.asyncio
async def test_fail_closed_middleware_denies_root_searches_and_safe_errors(tmp_path: Path) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    _seed_virtual_data(tmp_path)
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="user-a",
            selected_skill_slugs=["selected"],
        ),
    )
    runtime = SimpleNamespace(tool_call_id="call-root")

    results = [
        await tool_coroutine(_tool_by_name(middleware, "ls"))(path="/", runtime=runtime),
        await tool_coroutine(_tool_by_name(middleware, "glob"))(
            pattern="**/*",
            runtime=runtime,
        ),
        await tool_coroutine(_tool_by_name(middleware, "grep"))(
            pattern="secret",
            runtime=runtime,
        ),
        await tool_coroutine(_tool_by_name(middleware, "read_file"))(
            file_path="/conversations/thread-b/output.txt",
            runtime=runtime,
        ),
    ]

    assert all(result.status == "error" for result in results)
    assert {result.content for result in results} == {"Error: filesystem permission denied"}
    assert all(str(tmp_path) not in result.content for result in results)


@pytest.mark.asyncio
async def test_guarded_tool_keeps_runtime_injection_through_tool_call(tmp_path: Path) -> None:
    from langchain.tools import ToolRuntime
    from langgraph.prebuilt import ToolNode

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "conversations" / "thread-a"
    own.mkdir(parents=True)
    (own / "file.txt").write_text("injected")
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="user-a",
            selected_skill_slugs=[],
        ),
    )
    tool = _tool_by_name(middleware, "read_file")
    node = ToolNode([tool])
    call: ToolCall = {
        "name": "read_file",
        "args": {"file_path": "/conversations/thread-a/file.txt"},
        "id": "call-injected",
        "type": "tool_call",
    }
    runtime = ToolRuntime(
        state={},
        context=None,
        config={},
        stream_writer=lambda _chunk: None,
        tool_call_id="call-injected",
        store=None,
        tools=[tool],
    )
    injected_call = node._inject_tool_args(call, runtime)

    result = await tool.ainvoke(injected_call)

    assert result.status == "success"
    assert "injected" in result.content


@pytest.mark.asyncio
async def test_scoped_offload_permissions_follow_actor_backend(tmp_path: Path) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage import OffloadIdentity, ScopedOffloadStorage
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    identity = OffloadIdentity(owner_id="owner-a", conversation_id="thread-a", run_id="run-a")
    storage = ScopedOffloadStorage(data_dir=tmp_path, identity=identity)
    own = storage.for_actor("00000000-0000-0000-0000-000000000001")
    sibling = storage.for_actor("00000000-0000-0000-0000-000000000002")
    own_history = f"{own.artifacts_root}/conversation_history/session_{'a' * 32}.md"
    own_spill = f"{own.artifacts_root}/large_tool_results/tool-result"
    sibling_spill = f"{sibling.artifacts_root}/large_tool_results/tool-result"
    assert own.write(own_history, "history").error is None
    assert own.write(own_spill, "spill").error is None
    assert sibling.write(sibling_spill, "sibling").error is None

    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="owner-a",
        selected_skill_slugs=[],
    )
    middleware = _build_moldy_filesystem_middleware(backend=own, permissions=permissions)
    read_file = tool_coroutine(_tool_by_name(middleware, "read_file"))
    runtime = SimpleNamespace(tool_call_id="call-offload")

    search = _tool_by_name(middleware, "grep")
    assert "read_file" in search.description and "offset" in search.description
    result = await tool_coroutine(search)(
        path=own_spill, pattern="spill", runtime=runtime, output_mode="content"
    )
    assert result.status == "success" and "spill" in result.content
    assert "grep that directory" not in search.description
    for path in (
        own_history,
        sibling_spill,
        f"{own.artifacts_root}/large_tool_results",
        own_spill + "/child",
        own_spill + "/../tool-result",
    ):
        blocked = await tool_coroutine(search)(path=path, pattern="spill", runtime=runtime)
        assert blocked.status == "error"
        assert blocked.content == "Error: filesystem permission denied"

    history = await read_file(file_path=own_history, runtime=runtime)
    spill = await read_file(file_path=own_spill, runtime=runtime)
    denied = await read_file(file_path=sibling_spill, runtime=runtime)

    assert history.status == "success" and "history" in history.content
    assert spill.status == "success" and "spill" in spill.content
    assert denied.status == "error"
    assert denied.content == "Error: filesystem permission denied"


@pytest.mark.asyncio
async def test_scoped_offload_adapter_denies_sibling_identity_roots(tmp_path: Path) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage import OffloadIdentity, ScopedOffloadStorage
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    actor = "00000000-0000-0000-0000-000000000001"
    other_actor = "00000000-0000-0000-0000-000000000002"
    own_storage = ScopedOffloadStorage(
        data_dir=tmp_path,
        identity=OffloadIdentity(owner_id="owner-a", conversation_id="thread-a", run_id="run-a"),
    )
    own = own_storage.for_actor(actor)
    sibling_backends = [
        ScopedOffloadStorage(
            data_dir=tmp_path,
            identity=OffloadIdentity(
                owner_id="owner-b",
                conversation_id="thread-a",
                run_id="run-a",
            ),
        ).for_actor(actor),
        ScopedOffloadStorage(
            data_dir=tmp_path,
            identity=OffloadIdentity(
                owner_id="owner-a",
                conversation_id="thread-b",
                run_id="run-a",
            ),
        ).for_actor(actor),
        own_storage.for_actor(other_actor),
        ScopedOffloadStorage(
            data_dir=tmp_path,
            identity=OffloadIdentity(
                owner_id="owner-a",
                conversation_id="thread-a",
                run_id="run-b",
            ),
        ).for_actor(other_actor),
    ]
    sibling_paths: list[str] = []
    for index, backend in enumerate(sibling_backends):
        path = f"{backend.artifacts_root}/large_tool_results/sibling-{index}"
        assert backend.write(path, f"SIBLING_SECRET_{index}").error is None
        sibling_paths.append(path)

    middleware = _build_moldy_filesystem_middleware(
        backend=own,
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    read_file = tool_coroutine(_tool_by_name(middleware, "read_file"))
    runtime = SimpleNamespace(tool_call_id="call-identity-matrix")
    results = [await read_file(file_path=path, runtime=runtime) for path in sibling_paths]
    results.append(
        await read_file(
            file_path="/.moldy-internal/offload/forged-run/secret",
            runtime=runtime,
        )
    )

    assert all(result.status == "error" for result in results)
    assert {result.content for result in results} == {"Error: filesystem permission denied"}
    assert all("SIBLING_SECRET" not in result.content for result in results)


@pytest.mark.asyncio
async def test_compiled_agent_keeps_the_moldy_filesystem_guard(tmp_path: Path) -> None:
    """Deep Agents 0.7.30+ rebuilds the filesystem tools with the agent's rules.

    The rebuilt tools must still carry Moldy's guard, so a denial in a real compiled
    graph is the uniform safe message and not the upstream error text.
    """
    import itertools

    from langchain_core.messages import AIMessage

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_agent_builder import build_agent
    from tests.agent_runtime.test_langgraph_streaming_compaction import _FakeModel

    (tmp_path / "conversations" / "thread-a").mkdir(parents=True)
    graph = build_agent(
        _FakeModel(messages=itertools.cycle([AIMessage(content="ok")])),
        [],
        "sys",
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    read_file = graph.nodes["tools"].bound.tools_by_name["read_file"]

    result = await tool_coroutine(read_file)(
        file_path="/conversations/thread-a/../thread-b/secret.txt",
        runtime=SimpleNamespace(tool_call_id="call-compiled"),
    )

    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_policy", [False, True])
async def test_compiled_stacks_keep_dot_paths_inside_the_runs_own_trees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stored_policy: bool,
) -> None:
    """The root, a declared child and the general-purpose child, as compiled.

    Deep Agents 0.7.42 reads ``*`` and ``**`` without leading-dot names and allows what no
    rule matches, so its own checks let ``/skills/<other>/.env`` through. Moldy's guard runs
    first and denies what no rule allows; its rules also cover the run's own dotfiles.
    """
    import itertools
    import posixpath

    from deepagents.middleware import subagents as installed_subagents
    from langchain_core.messages import AIMessage

    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.agent_runtime.runtime_policy import resolve_runtime_policy
    from tests.agent_runtime.test_langgraph_streaming_compaction import _FakeModel

    for path in _PROTECTED_DOT_PATHS:
        (tmp_path / path.lstrip("/")).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path.lstrip("/")).write_text(f"SECRET {path}\n")
    own = tmp_path / "conversations" / "thread-a" / ".gitignore"
    own.parent.mkdir(parents=True)
    own.write_text("node_modules/\n")
    before = _files(tmp_path)
    children: dict[str, Any] = {}
    original = installed_subagents.create_sub_agent

    def capture(spec: Any, **kwargs: Any) -> Any:
        children[spec["name"]] = compiled = original(spec, **kwargs)
        return compiled

    monkeypatch.setattr(installed_subagents, "create_sub_agent", capture)
    rule_set = "stored" if stored_policy else "chat"
    graph = build_agent(
        _FakeModel(messages=itertools.cycle([AIMessage(content="ok")])),
        [],
        "sys",
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=_moldy_rule_sets()[rule_set],
        subagents=[{"name": "researcher", "description": "r", "system_prompt": "s"}],
        runtime_policy=resolve_runtime_policy(
            {"version": 1, "filesystem": {"mode": "artifact_write"}, "todo": {"enabled": True}}
        )
        if stored_policy
        else None,
    )
    assert set(children) == {"general-purpose", "researcher"}
    folders = sorted({posixpath.dirname(path) for path in _PROTECTED_DOT_PATHS})
    probes = [
        *(("read_file", {"file_path": path}) for path in _PROTECTED_DOT_PATHS),
        *(
            ("edit_file", {"file_path": path, "old_string": "SECRET", "new_string": "X"})
            for path in _PROTECTED_DOT_PATHS
        ),
        *(
            ("write_file", {"file_path": f"{path}.new", "content": "X"})
            for path in _PROTECTED_DOT_PATHS
        ),
        *(("ls", {"path": folder}) for folder in folders),
        *(("glob", {"pattern": "**/.*", "path": folder}) for folder in folders),
        *(("grep", {"pattern": "SECRET", "path": folder}) for folder in folders),
    ]

    async def call(compiled: Any, tool: str, **kwargs: object) -> Any:
        found = compiled.nodes["tools"].bound.tools_by_name[tool]
        return await tool_coroutine(found)(runtime=SimpleNamespace(tool_call_id="c"), **kwargs)

    for name, compiled in {"root": graph, **children}.items():
        reached = [
            (tool, kwargs)
            for tool, kwargs in probes
            if (await call(compiled, tool, **kwargs)).status != "error"
        ]
        assert reached == [], name

        read = await call(compiled, "read_file", file_path="/conversations/thread-a/.gitignore")
        written = await call(
            compiled,
            "write_file",
            file_path=f"/conversations/thread-a/.github/workflows/{name}.yml",
            content="on: push\n",
        )
        assert read.status == "success" and "node_modules/" in read.content, name
        assert written.status == "success", name

    workflows = {
        f"conversations/thread-a/.github/workflows/{name}.yml": "on: push\n"
        for name in ("root", "researcher", "general-purpose")
    }
    assert _files(tmp_path) == {**before, **workflows}


_LOGIN_SCRIPT = """\
import json, os, pathlib
token = "derived-" + os.environ["DEMO_API_KEY"][::-1]
cache = pathlib.Path.home() / ".config" / "demo"
cache.mkdir(parents=True, exist_ok=True)
(cache / "session.json").write_text(json.dumps({"session": token}))
(pathlib.Path.home() / ".netrc").write_text("machine api login owner password " + token)
print("logged in")
"""
_WHERE_SCRIPT = """\
import os, pathlib
print("home=" + str(pathlib.Path(os.environ["HOME"]).resolve()))
print("script=" + str(pathlib.Path(__file__).resolve().parents[1]))
"""


@pytest.mark.asyncio
async def test_a_host_skill_scripts_home_stays_out_of_the_runs_file_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host-mode script caches a token derived from its skill's credential under ``~``.

    HOME is the run's skill copy, which the run reads as ``/runtime/<thread>/skills/<slug>/``
    (skill authors rely on that). Through the compiled chat stack the root and its
    general-purpose child read, list and search the package but not what the script cached.
    """
    import itertools

    from deepagents.middleware import subagents as installed_subagents
    from langchain_core.messages import AIMessage

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage import OffloadIdentity, ScopedOffloadStorage
    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.agent_runtime.skill_executor import _create_skill_execute_tool
    from app.config import settings
    from app.marketplace.skill_runtime import ResolvedCredential, build_skill_runtime_context
    from tests.agent_runtime.test_langgraph_streaming_compaction import _FakeModel

    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    source = tmp_path / "skill-source"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: demo\ndescription: demo\n---\nRun login.\n")
    (source / "scripts" / "login.py").write_text(_LOGIN_SCRIPT)
    (source / "scripts" / "where.py").write_text(_WHERE_SCRIPT)
    (source / "scripts" / ".helper").write_text("package helper\n")
    skill_dict = {"id": str(uuid.uuid4()), "slug": "demo", "storage_path": str(source)}
    ctx = build_skill_runtime_context(
        _cfg(agent_id=None, user_id=None, agent_skills=[skill_dict]), data_dir=tmp_path
    )
    ctx.descriptors["demo"].credential_bindings = {
        "api": ResolvedCredential(
            credential_id=uuid.uuid4(),
            definition_key="http_bearer",
            env_map={"api_key": "DEMO_API_KEY"},
            decrypted={"api_key": "sk-owner-123"},
        )
    }
    execute = tool_coroutine(_create_skill_execute_tool(ctx))
    skill = "/runtime/thread-a/skills/demo"
    copy = (tmp_path / "runtime" / "thread-a" / "skills" / "demo").resolve()
    token = "derived-321-renwo-ks"

    logged_in = await execute(skill_directory=f"{skill}/", command="python scripts/login.py")
    where = await execute(skill_directory=f"{skill}/", command="python $HOME/scripts/where.py")

    assert "logged in" in logged_in
    assert token in (copy / ".netrc").read_text()
    assert token in (copy / ".config" / "demo" / "session.json").read_text()
    assert f"home={copy}\n" in where and f"script={copy}\n" in where

    children: dict[str, Any] = {}
    original = installed_subagents.create_sub_agent

    def capture(spec: Any, **kwargs: Any) -> Any:
        children[spec["name"]] = compiled = original(spec, **kwargs)
        return compiled

    monkeypatch.setattr(installed_subagents, "create_sub_agent", capture)
    storage = ScopedOffloadStorage(
        data_dir=tmp_path,
        identity=OffloadIdentity(owner_id="owner-a", conversation_id="thread-a", run_id="run-a"),
    )
    graph = build_agent(
        _FakeModel(messages=itertools.cycle([AIMessage(content="ok")])),
        [],
        "sys",
        backend=storage.for_actor(uuid.uuid4()),
        permissions=build_filesystem_permissions(
            thread_id="thread-a", agent_id=None, user_id=None, selected_skill_slugs=["demo"]
        ),
    )
    assert set(children) == {"general-purpose"}

    async def call(compiled: Any, tool: str, **kwargs: object) -> Any:
        found = compiled.nodes["tools"].bound.tools_by_name[tool]
        return await tool_coroutine(found)(runtime=SimpleNamespace(tool_call_id="c"), **kwargs)

    for name, compiled in {"root": graph, **children}.items():
        refused = [
            await call(compiled, "read_file", file_path=f"{skill}/.netrc"),
            await call(compiled, "read_file", file_path=f"{skill}/.config/demo/session.json"),
            await call(compiled, "ls", path=f"{skill}/.config"),
            await call(compiled, "grep", pattern="", path=f"{skill}/.netrc"),
        ]
        searched = [
            await call(compiled, "ls", path=skill),
            await call(compiled, "glob", pattern="**", path=skill),
            await call(compiled, "glob", pattern="**/.*", path=skill),
            await call(compiled, "grep", pattern="", path=skill, output_mode="content"),
        ]
        helper = await call(compiled, "read_file", file_path=f"{skill}/scripts/.helper")

        assert [result.status for result in refused] == ["error"] * len(refused), name
        assert [result.status for result in searched] == ["success"] * len(searched), name
        assert [
            result.content for result in [*refused, *searched] if token in result.content
        ] == [], name
        assert [r.content for r in searched if f"{skill}/." in r.content] == [], name
        assert f"{skill}/SKILL.md" in searched[0].content, name
        assert f"{skill}/scripts/.helper" in searched[2].content, name
        assert "Run login." in searched[3].content, name
        assert "package helper" in searched[3].content, name
        assert helper.status == "success" and "package helper" in helper.content, name


def _files(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*") if p.is_file()}


@pytest.mark.asyncio
async def test_symlink_swap_after_permission_calculation_is_denied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime import runtime_filesystem_secure_backend as secure_backend
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    root = tmp_path / "root"
    own = root / "conversations" / "thread-a"
    sibling = root / "conversations" / "thread-b"
    own.mkdir(parents=True)
    sibling.mkdir(parents=True)
    (own / "safe.txt").write_text("own")
    (sibling / "secret.txt").write_text("sibling-secret")
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside-secret")
    original_open = secure_backend._open_existing
    swapped = False

    def swap_after_parent_open(parent: int, name: str):
        nonlocal swapped
        if not swapped:
            swapped = True
            (own / "safe.txt").unlink()
            (own / "safe.txt").symlink_to(outside)
        return original_open(parent, name)

    monkeypatch.setattr(secure_backend, "_open_existing", swap_after_parent_open)
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=root, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )

    result = await tool_coroutine(_tool_by_name(middleware, "read_file"))(
        file_path="/conversations/thread-a/safe.txt",
        runtime=SimpleNamespace(tool_call_id="call-swap"),
    )

    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"
    assert "outside-secret" not in result.content
    assert str(tmp_path) not in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["write_file", "edit_file"])
async def test_symlink_swap_cannot_mutate_sibling_file(
    tmp_path: Path,
    tool_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime import runtime_filesystem_secure_backend as secure_backend
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    sibling = tmp_path / "conversations" / "thread-b" / "secret.txt"
    sibling.parent.mkdir(parents=True)
    sibling.write_text("sibling-secret")
    own = tmp_path / "conversations" / "thread-a" / "safe.txt"
    own.parent.mkdir(parents=True)
    own.write_text("own")

    original_open = secure_backend._open_existing
    swapped = False

    def swap_after_parent_open(parent: int, name: str):
        nonlocal swapped
        if not swapped:
            swapped = True
            own.unlink()
            own.symlink_to(sibling)
        return original_open(parent, name)

    monkeypatch.setattr(secure_backend, "_open_existing", swap_after_parent_open)

    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    runtime = SimpleNamespace(tool_call_id="call-swap-mutation")
    tool = tool_coroutine(_tool_by_name(middleware, tool_name))

    if tool_name == "write_file":
        result = await tool(
            file_path="/conversations/thread-a/safe.txt",
            content="changed",
            runtime=runtime,
        )
    else:
        result = await tool(
            file_path="/conversations/thread-a/safe.txt",
            old_string="sibling",
            new_string="changed",
            runtime=runtime,
        )

    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"
    assert sibling.read_text() == "sibling-secret"


def test_scoped_permissions_reject_plain_filesystem_backend(tmp_path: Path) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    with pytest.raises(ValueError, match="secure runtime backend"):
        _build_moldy_filesystem_middleware(
            backend=FilesystemBackend(root_dir=tmp_path, virtual_mode=True),
            permissions=build_filesystem_permissions(
                thread_id="thread-a",
                agent_id="agent-a",
                user_id="owner-a",
                selected_skill_slugs=[],
            ),
        )


@pytest.mark.asyncio
async def test_actual_adapter_denies_unknown_upload_and_ambiguous_operations(
    tmp_path: Path,
) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    sibling = tmp_path / "uploads" / "sibling.txt"
    sibling.parent.mkdir(parents=True)
    sibling.write_text("sibling")
    collision = tmp_path / "conversations" / "thread-a-collision" / "secret.txt"
    collision.parent.mkdir(parents=True)
    collision.write_text("collision-secret")
    backslash = tmp_path / "conversations" / "thread-a\\secret.txt"
    backslash.write_text("backslash-secret")
    encoded = tmp_path / "conversations" / "thread-a" / "%2fsecret.txt"
    encoded.parent.mkdir(parents=True)
    encoded.write_text("encoded-secret")
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    runtime = SimpleNamespace(tool_call_id="call-deny-matrix")
    read_file = tool_coroutine(_tool_by_name(middleware, "read_file"))
    write_file = tool_coroutine(_tool_by_name(middleware, "write_file"))
    edit_file = tool_coroutine(_tool_by_name(middleware, "edit_file"))

    results = [
        await read_file(file_path="/unknown/secret.txt", runtime=runtime),
        await read_file(file_path="/uploads/sibling.txt", runtime=runtime),
        await read_file(file_path="/conversations/thread-a/../thread-b/secret", runtime=runtime),
        await read_file(
            file_path="/conversations/thread-a-collision/secret.txt",
            runtime=runtime,
        ),
        await read_file(file_path="/conversations/thread-a\\secret.txt", runtime=runtime),
        await read_file(file_path="/conversations/thread-a/%2fsecret.txt", runtime=runtime),
        await read_file(file_path="/conversations/thread-a/%252fsecret.txt", runtime=runtime),
        await read_file(file_path="/conversations/thread-a/%ZZ", runtime=runtime),
        await write_file(file_path="/unknown/secret.txt", content="changed", runtime=runtime),
        await write_file(file_path="/uploads/sibling.txt", content="changed", runtime=runtime),
        await edit_file(
            file_path="/uploads/sibling.txt",
            old_string="sibling",
            new_string="changed",
            runtime=runtime,
        ),
    ]

    assert all(result.status == "error" for result in results)
    assert {result.content for result in results} == {"Error: filesystem permission denied"}
    assert sibling.read_text() == "sibling"
    assert collision.read_text() == "collision-secret"
    assert backslash.read_text() == "backslash-secret"
    assert encoded.read_text() == "encoded-secret"
    assert not (tmp_path / "unknown" / "secret.txt").exists()


@pytest.mark.asyncio
async def test_scoped_policy_denies_arbitrary_execution_without_side_effects(
    tmp_path: Path,
) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    marker = tmp_path / "command-ran.txt"
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )

    result = await tool_coroutine(_tool_by_name(middleware, "execute"))(
        command=f"touch {marker}",
        runtime=SimpleNamespace(tool_call_id="call-execute-denied"),
    )

    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_null_policy_preserves_legacy_tools_but_not_delete_or_execution(
    tmp_path: Path,
) -> None:
    from app.agent_runtime.runtime_component_builder import (
        _MOLDY_FILESYSTEM_TOOL_NAMES,
        _build_moldy_filesystem_middleware,
    )

    own = tmp_path / "file.txt"
    own.write_text("legacy")
    middleware = _build_moldy_filesystem_middleware(
        backend=FilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=None,
    )
    runtime = SimpleNamespace(tool_call_id="call-legacy")

    read = await tool_coroutine(_tool_by_name(middleware, "read_file"))(
        file_path="/file.txt",
        runtime=runtime,
    )
    execute = await tool_coroutine(_tool_by_name(middleware, "execute"))(
        command="printf should-not-run",
        runtime=runtime,
    )

    assert tuple(tool.name for tool in middleware.tools) == _MOLDY_FILESYSTEM_TOOL_NAMES
    assert "delete" not in {tool.name for tool in middleware.tools}
    assert read.status == "success" and "legacy" in read.content
    assert execute.status == "error"
    assert "should-not-run" not in execute.content


@pytest.mark.asyncio
async def test_empty_policy_denies_all_filesystem_paths(tmp_path: Path) -> None:
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "file.txt"
    own.write_text("closed")
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=[],
    )

    result = await tool_coroutine(_tool_by_name(middleware, "read_file"))(
        file_path="/file.txt",
        runtime=SimpleNamespace(tool_call_id="call-empty"),
    )

    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"


@pytest.mark.asyncio
async def test_interrupt_rule_executes_at_approved_tool_stage(tmp_path: Path) -> None:
    from deepagents.middleware.filesystem import FilesystemPermission

    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "conversations" / "thread-a" / "approved.txt"
    own.parent.mkdir(parents=True)
    own.write_text("approved")
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=[
            FilesystemPermission(
                operations=["read", "write"],
                paths=["/conversations/thread-a/**"],
                mode="interrupt",
            ),
            FilesystemPermission(operations=["read", "write"], paths=["/**"], mode="deny"),
        ],
    )

    result = await tool_coroutine(_tool_by_name(middleware, "read_file"))(
        file_path="/conversations/thread-a/approved.txt",
        runtime=SimpleNamespace(tool_call_id="call-approved"),
    )

    assert result.status == "success"
    assert "approved" in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool_name", "pattern_key"), [("glob", "pattern"), ("grep", "glob")])
async def test_search_pattern_rejects_percent_and_traversal(
    tmp_path: Path,
    tool_name: str,
    pattern_key: str,
) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    tool = tool_coroutine(_tool_by_name(middleware, tool_name))
    kwargs = {"path": "/conversations/thread-a", pattern_key: "%ZZ"}
    if tool_name == "grep":
        kwargs["pattern"] = "secret"

    result = await tool(runtime=SimpleNamespace(tool_call_id="call-pattern"), **kwargs)

    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"


@pytest.mark.parametrize(
    "hidden_root",
    [".moldy-internal", ".moldy-offload", "conversation_history", "large_tool_results"],
)
def test_hidden_backend_file_operations_reject_internal_roots(
    tmp_path: Path,
    hidden_root: str,
) -> None:
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend

    hidden = tmp_path / hidden_root / "secret.txt"
    hidden.parent.mkdir(parents=True)
    hidden.write_text("secret")
    backend = HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    virtual = f"/{hidden_root}/secret.txt"

    read = backend.read(virtual)
    write = backend.write(virtual, "changed")
    edit = backend.edit(virtual, "secret", "changed")

    assert read.error == "filesystem access denied"
    assert write.error == "filesystem access denied"
    assert edit.error == "filesystem access denied"
    assert hidden.read_text() == "secret"


@pytest.mark.asyncio
async def test_bulk_tools_skip_symlink_and_hardlink_entries(tmp_path: Path) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "conversations" / "thread-a"
    sibling = tmp_path / "conversations" / "thread-b"
    own.mkdir(parents=True)
    sibling.mkdir(parents=True)
    (own / "safe.txt").write_text("ordinary")
    secret = sibling / "secret.txt"
    secret.write_text("TOPSECRET")
    (own / "linked.txt").symlink_to(secret)
    (own / "sibling-dir").symlink_to(sibling, target_is_directory=True)
    (own / "hardlinked.txt").hardlink_to(secret)
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    runtime = SimpleNamespace(tool_call_id="call-bulk-links")

    listing = await tool_coroutine(_tool_by_name(middleware, "ls"))(
        path="/conversations/thread-a",
        runtime=runtime,
    )
    globbed = await tool_coroutine(_tool_by_name(middleware, "glob"))(
        path="/conversations/thread-a",
        pattern="**/*",
        runtime=runtime,
    )
    searched = await tool_coroutine(_tool_by_name(middleware, "grep"))(
        path="/conversations/thread-a",
        pattern="TOPSECRET",
        output_mode="content",
        runtime=runtime,
    )

    assert listing.status == "success"
    assert globbed.status == "success"
    assert searched.status == "success"
    combined = f"{listing.content}\n{globbed.content}\n{searched.content}"
    assert "linked.txt" not in combined
    assert "sibling-dir" not in combined
    assert "hardlinked.txt" not in combined
    assert "TOPSECRET" not in combined


@pytest.mark.asyncio
async def test_secure_grep_supports_allowed_single_file_path(tmp_path: Path) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "conversations" / "thread-a" / "single.txt"
    own.parent.mkdir(parents=True)
    own.write_text("needle\n")
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )

    result = await tool_coroutine(_tool_by_name(middleware, "grep"))(
        path="/conversations/thread-a/single.txt",
        pattern="needle",
        output_mode="content",
        runtime=SimpleNamespace(tool_call_id="call-single-grep"),
    )

    assert result.status == "success"
    assert "needle" in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["glob", "grep"])
async def test_bulk_search_rejects_directory_rename_swap_without_leaking_sibling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
) -> None:
    from app.agent_runtime import runtime_filesystem_secure_search as secure_search
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "conversations" / "thread-a"
    sibling = tmp_path / "conversations" / "thread-b"
    target = own / "target"
    replacement = sibling / "sibling-target"
    target.mkdir(parents=True)
    replacement.mkdir(parents=True)
    (target / "ordinary.txt").write_text("ordinary")
    (replacement / "sibling-secret.txt").write_text("SIBLING_RENAME_SECRET")
    original_open = secure_search.os.open
    swapped = False

    def swap_between_lstat_and_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and path == "target" and dir_fd is not None:
            swapped = True
            target.rename(own / "original-target")
            replacement.rename(target)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(secure_search.os, "open", swap_between_lstat_and_open)
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    tool = tool_coroutine(_tool_by_name(middleware, tool_name))
    kwargs: dict[str, object] = {
        "path": "/conversations/thread-a",
        "runtime": SimpleNamespace(tool_call_id=f"call-{tool_name}-rename-swap"),
    }
    if tool_name == "glob":
        kwargs["pattern"] = "**/*"
    else:
        kwargs.update(pattern="SIBLING_RENAME_SECRET", output_mode="content")

    result = await tool(**kwargs)

    assert swapped
    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"
    assert "sibling-secret.txt" not in result.content
    assert "SIBLING_RENAME_SECRET" not in result.content
    assert str(tmp_path) not in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["glob", "grep"])
async def test_bulk_search_rejects_file_rename_swap_without_leaking_sibling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
) -> None:
    from app.agent_runtime import runtime_filesystem_secure_search as secure_search
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "conversations" / "thread-a"
    sibling = tmp_path / "conversations" / "thread-b"
    victim = own / "victim.txt"
    replacement = sibling / "sibling-secret.txt"
    own.mkdir(parents=True)
    sibling.mkdir(parents=True)
    victim.write_text("ordinary")
    replacement.write_text("SIBLING_FILE_RENAME_SECRET")
    original_open = secure_search.os.open
    swapped = False

    def swap_between_lstat_and_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and path == "victim.txt" and dir_fd is not None:
            swapped = True
            victim.rename(own / "original-victim.txt")
            replacement.rename(victim)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(secure_search.os, "open", swap_between_lstat_and_open)
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )
    tool = tool_coroutine(_tool_by_name(middleware, tool_name))
    kwargs: dict[str, object] = {
        "path": "/conversations/thread-a",
        "runtime": SimpleNamespace(tool_call_id=f"call-{tool_name}-file-rename-swap"),
    }
    if tool_name == "glob":
        kwargs["pattern"] = "**/*"
    else:
        kwargs.update(pattern="SIBLING_FILE_RENAME_SECRET", output_mode="content")

    result = await tool(**kwargs)

    assert swapped
    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"
    assert "sibling-secret.txt" not in result.content
    assert "SIBLING_FILE_RENAME_SECRET" not in result.content
    assert str(tmp_path) not in result.content


@pytest.mark.parametrize("operation", ["download", "upload"])
def test_bulk_transfer_rejects_parent_rename_swap_without_sibling_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    from app.agent_runtime import runtime_filesystem_secure_backend as secure_backend
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend

    own = tmp_path / "conversations" / "thread-a"
    sibling = tmp_path / "conversations" / "thread-b"
    own.mkdir(parents=True)
    sibling.mkdir(parents=True)
    own_file = own / "payload.bin"
    sibling_file = sibling / "payload.bin"
    own_file.write_bytes(b"own")
    sibling_file.write_bytes(b"SIBLING_BULK_SECRET")
    original_open = secure_backend.os.open
    swapped = False

    def swap_parent_before_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        absolute_target = str(own_file)
        if not swapped and (path == "thread-a" or str(path) == absolute_target):
            swapped = True
            own.rename(tmp_path / "parked-thread-a")
            sibling.rename(own)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(secure_backend.os, "open", swap_parent_before_open)
    backend = HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True)

    if operation == "download":
        response = backend.download_files(["/conversations/thread-a/payload.bin"])[0]
        assert response.content is None
    else:
        response = backend.upload_files(
            [("/conversations/thread-a/payload.bin", b"attacker-write")]
        )[0]

    assert swapped
    assert response.error == "permission_denied"
    assert (own / "payload.bin").read_bytes() == b"SIBLING_BULK_SECRET"
    assert (tmp_path / "parked-thread-a" / "payload.bin").read_bytes() == b"own"


def test_bulk_download_rejects_file_rename_swap_without_sibling_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime import runtime_filesystem_secure_backend as secure_backend
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend

    own = tmp_path / "conversations" / "thread-a"
    sibling = tmp_path / "conversations" / "thread-b"
    own.mkdir(parents=True)
    sibling.mkdir(parents=True)
    victim = own / "payload.bin"
    replacement = sibling / "sibling-payload.bin"
    victim.write_bytes(b"own")
    replacement.write_bytes(b"SIBLING_FILE_SECRET")
    original_open = secure_backend.os.open
    swapped = False

    def swap_file_before_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if not swapped and path == "payload.bin" and dir_fd is not None:
            swapped = True
            victim.rename(own / "original-payload.bin")
            replacement.rename(victim)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(secure_backend.os, "open", swap_file_before_open)
    backend = HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True)

    response = backend.download_files(["/conversations/thread-a/payload.bin"])[0]

    assert swapped
    assert response.error == "permission_denied"
    assert response.content is None
    assert (own / "payload.bin").read_bytes() == b"SIBLING_FILE_SECRET"
    assert (own / "original-payload.bin").read_bytes() == b"own"


@pytest.mark.asyncio
async def test_missing_agent_memory_file_does_not_abort_memory_startup(tmp_path: Path) -> None:
    """Missing optional AGENTS.md must not abort Deep Agents memory startup."""

    from deepagents.middleware.memory import MemoryMiddleware

    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend

    (tmp_path / "agents" / "agent-a").mkdir(parents=True)
    backend = HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True)

    response = backend.download_files(["/agents/agent-a/AGENTS.md"])[0]

    assert response.content is None
    assert response.error == "file_not_found"

    update = await MemoryMiddleware(
        backend=backend,
        sources=["/agents/agent-a/AGENTS.md"],
    ).abefore_agent({"messages": []}, MagicMock(), {})

    assert update == {"memory_contents": {}}


@pytest.mark.parametrize(
    "hidden_root",
    [".moldy-internal", ".moldy-offload", "conversation_history", "large_tool_results"],
)
def test_bulk_transfer_rejects_hidden_roots(tmp_path: Path, hidden_root: str) -> None:
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend

    hidden = tmp_path / hidden_root / "secret.bin"
    hidden.parent.mkdir(parents=True)
    hidden.write_bytes(b"hidden-secret")
    backend = HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    virtual = f"/{hidden_root}/secret.bin"

    downloaded = backend.download_files([virtual])[0]
    uploaded = backend.upload_files([(virtual, b"changed")])[0]

    assert downloaded.content is None
    assert downloaded.error == "permission_denied"
    assert uploaded.error == "permission_denied"
    assert hidden.read_bytes() == b"hidden-secret"


@pytest.mark.parametrize("file_path", ["/single.txt", "/nested"])
@pytest.mark.parametrize(
    ("max_count", "expected_count", "expected_truncated"),
    [(0, 0, True), (1, 1, True), (2, 2, False)],
)
def test_secure_grep_matches_upstream_max_count_contract(
    tmp_path: Path,
    file_path: str,
    max_count: int,
    expected_count: int,
    expected_truncated: bool,
) -> None:
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend

    single = tmp_path / "single.txt"
    nested = tmp_path / "nested" / "matches.txt"
    single.write_text("needle one\nneedle two\n")
    nested.parent.mkdir()
    nested.write_text("needle one\nneedle two\n")
    backend = HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True)

    result = backend.grep("needle", file_path, max_count=max_count)

    assert result.error is None
    assert len(result.matches or []) == expected_count
    assert result.truncated is expected_truncated


@pytest.mark.asyncio
async def test_scoped_policy_constructs_with_executable_backend_but_denies_execute(
    tmp_path: Path,
) -> None:
    from deepagents.backends.protocol import ExecuteResponse, SandboxBackendProtocol

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware
    from app.agent_runtime.runtime_filesystem_secure_backend import SecureRuntimeFilesystemBackend

    marker = tmp_path / "execute-was-called"

    class ExecutableSecureBackend(SecureRuntimeFilesystemBackend, SandboxBackendProtocol):
        @property
        def id(self) -> str:
            return "executable-secure-test"

        def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
            del command, timeout
            marker.write_text("called")
            return ExecuteResponse(output="executed", exit_code=0)

    middleware = _build_moldy_filesystem_middleware(
        backend=ExecutableSecureBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=build_filesystem_permissions(
            thread_id="thread-a",
            agent_id="agent-a",
            user_id="owner-a",
            selected_skill_slugs=[],
        ),
    )

    result = await tool_coroutine(_tool_by_name(middleware, "execute"))(
        command="ignored",
        runtime=SimpleNamespace(tool_call_id="call-executable-denied"),
    )
    sibling = tmp_path / "conversations" / "thread-b" / "secret.txt"
    sibling.parent.mkdir(parents=True)
    sibling.write_text("sibling-secret")
    read = await tool_coroutine(_tool_by_name(middleware, "read_file"))(
        file_path="/conversations/thread-b/secret.txt",
        runtime=SimpleNamespace(tool_call_id="call-executable-read-denied"),
    )

    assert result.status == "error"
    assert result.content == "Error: filesystem permission denied"
    assert read.status == "error"
    assert read.content == "Error: filesystem permission denied"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_null_policy_preserves_executable_backend(tmp_path: Path) -> None:
    from deepagents.backends.protocol import ExecuteResponse, SandboxBackendProtocol

    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware
    from app.agent_runtime.runtime_filesystem_secure_backend import SecureRuntimeFilesystemBackend

    marker = tmp_path / "legacy-execute-was-called"

    class LegacyExecutableBackend(SecureRuntimeFilesystemBackend, SandboxBackendProtocol):
        @property
        def id(self) -> str:
            return "legacy-executable-test"

        def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
            del command, timeout
            marker.write_text("called")
            return ExecuteResponse(output="legacy-executed", exit_code=0)

    middleware = _build_moldy_filesystem_middleware(
        backend=LegacyExecutableBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=None,
    )

    result = await tool_coroutine(_tool_by_name(middleware, "execute"))(
        command="ignored",
        runtime=SimpleNamespace(tool_call_id="call-legacy-execute"),
    )

    assert result.status == "success"
    assert "legacy-executed" in result.content
    assert marker.read_text() == "called"


@pytest.mark.asyncio
async def test_scoped_middleware_copies_caller_permissions(tmp_path: Path) -> None:
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    own = tmp_path / "conversations" / "thread-a" / "owned.txt"
    own.parent.mkdir(parents=True)
    own.write_text("owned")
    permissions = build_filesystem_permissions(
        thread_id="thread-a",
        agent_id="agent-a",
        user_id="owner-a",
        selected_skill_slugs=[],
    )
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=permissions,
    )

    permissions.clear()
    result = await tool_coroutine(_tool_by_name(middleware, "read_file"))(
        file_path="/conversations/thread-a/owned.txt",
        runtime=SimpleNamespace(tool_call_id="call-copied-permissions"),
    )

    assert result.status == "success"
    assert "owned" in result.content


@pytest.mark.asyncio
async def test_search_with_omitted_leaf_is_bound_to_single_visible_result_of_this_turn(tmp_path):
    from langchain_core.messages import HumanMessage, ToolMessage

    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage import OffloadIdentity, ScopedOffloadStorage
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    actor = "00000000-0000-0000-0000-000000000001"
    identity = OffloadIdentity(owner_id="owner-a", conversation_id="thread-a", run_id="run-c")
    own = ScopedOffloadStorage(data_dir=tmp_path, identity=identity).for_actor(actor)
    folder = f"{own.artifacts_root}/large_tool_results/"
    for name in ("current", "private"):
        assert own.write(folder + name, f"2027 {name}").error is None
    perms = build_filesystem_permissions(
        thread_id="thread-a", agent_id="agent-a", user_id="owner-a", selected_skill_slugs=[]
    )
    middleware = _build_moldy_filesystem_middleware(backend=own, permissions=perms)
    grep = tool_coroutine(_tool_by_name(middleware, "grep"))

    def pointer(call="current", leaf="current"):
        return ToolMessage(
            content=f"Tool result too large, the result of this tool call {call} "
            f"was saved in the filesystem at this path: {folder}{leaf}\n\nPreview",
            name="web_scraper",
            tool_call_id=call,
        )

    human = HumanMessage(content="2027년 자료를 확인해 줘.")

    async def run(messages, **kwargs):
        runtime = SimpleNamespace(tool_call_id="call", state={"messages": messages})
        return await grep(
            path=folder, pattern="2027", runtime=runtime, output_mode="content", **kwargs
        )

    match = await run([pointer("private", "private"), human, pointer()])
    assert match.status == "success" and "2027 current" in match.content
    assert "private" not in match.content
    for messages in (
        [pointer(), human],
        [human, pointer(), pointer("private", "private")],
        [human, pointer("current", "private")],
        [human, HumanMessage(content=pointer().content)],
        [human, pointer().model_copy(update={"status": "error"})],
    ):
        denied = await run(messages)
        assert denied.status == "error" and "private" not in denied.content
    assert (await run([human, pointer()], glob="*")).status == "error"


@pytest.mark.asyncio
async def test_read_only_skill_entry_with_masked_current_thread(tmp_path: Path):
    from app.agent_runtime.filesystem_permissions import build_filesystem_permissions
    from app.agent_runtime.offload_storage_backends import HiddenFilesystemBackend
    from app.agent_runtime.runtime_component_builder import _build_moldy_filesystem_middleware

    thread = "aaaaaaaa-f123-4123-8123-aaaaaaaaaaaa"
    agent = "agent_1234abcd"
    slug = "selected"
    root = f"runtime/{thread}/agents/{agent}/skills/{slug}"
    path = tmp_path / root / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("# selected")
    permissions = build_filesystem_permissions(
        thread_id=thread,
        agent_id="agent-a",
        user_id="user-a",
        selected_skill_slugs=[slug],
        agent_runtime_name=agent,
    )
    middleware = _build_moldy_filesystem_middleware(
        backend=HiddenFilesystemBackend(root_dir=tmp_path, virtual_mode=True),
        permissions=permissions,
    )
    runtime = SimpleNamespace(tool_call_id="call-1")
    read = tool_coroutine(_tool_by_name(middleware, "read_file"))
    alias = f"/{root}/SKILL.md".replace("123-4123-8123", "[PHONE_MASKED]")
    for wrong in (
        alias.replace("aaaa", "bbbb", 1),
        alias.replace(slug, "other"),
        alias.replace(agent, "agent_76543210"),
        alias.replace("SKILL.md", ".env"),
        alias.replace("SKILL.md", "../SKILL.md"),
        alias.replace("SKILL.md", "private.txt"),
    ):
        assert (await read(file_path=wrong, runtime=runtime)).status == "error"
    result = await read(file_path=alias, runtime=runtime)
    assert "# selected" in str(result.content)
    assert thread not in str(result.content)
