"""Only ``app/agent_runtime/deepagents_private.py`` imports Deep Agents internals (D1).

``pyproject.toml`` lets any 0.7 release of Deep Agents in. These tests are what make that
safe: a release that renames, removes or reshapes an internal Moldy relies on fails here,
before any run compiles a graph with it.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import Any

import pytest

from app.agent_runtime import deepagents_private

APP = Path(__file__).resolve().parents[1] / "app"
ALLOWED = {"agent_runtime/deepagents_private.py"}


def _private_imports(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if not (node.module == "deepagents" or node.module.startswith("deepagents.")):
                continue
            if any(part.startswith("_") for part in node.module.split(".")):
                found.append(node.module)
            found += [f"{node.module}.{a.name}" for a in node.names if a.name.startswith("_")]
        elif isinstance(node, ast.Import):
            found += [
                a.name
                for a in node.names
                if a.name.startswith("deepagents.")
                and any(part.startswith("_") for part in a.name.split("."))
            ]
    return found


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from deepagents.graph import _bind_backend\n", ["deepagents.graph._bind_backend"]),
        ("from deepagents._models import resolve_model\n", ["deepagents._models"]),
        ("import deepagents.middleware._fs_interrupt\n", ["deepagents.middleware._fs_interrupt"]),
        ("from deepagents.graph import create_deep_agent\nfrom app.x import _y\n", []),
    ],
)
def test_the_scanner_finds_private_imports(source: str, expected: list[str]) -> None:
    assert _private_imports(source) == expected


def test_only_the_boundary_module_imports_deepagents_internals() -> None:
    offenders = {
        path.relative_to(APP).as_posix(): found
        for path in sorted(APP.rglob("*.py"))
        if path.relative_to(APP).as_posix() not in ALLOWED
        and (found := _private_imports(path.read_text()))
    }
    assert offenders == {}


# The parameters each internal has in the version Moldy was built against. A release that
# changes one must be read before this list is updated: the callers depend on its meaning.
SIGNATURES: dict[str, list[str]] = {
    "_apply_custom_middleware": ["base", "custom", "core_names"],
    "_apply_excluded_middleware": ["stack", "profile", "matched_classes", "matched_names"],
    "_apply_profile_prompt": ["profile", "base_prompt"],
    "_apply_tool_description_overrides": ["tools", "overrides"],
    "_bind_backend": ["middleware", "backend"],
    "_build_interrupt_on_from_permissions": ["rules", "backend"],
    "_decode_data_url": ["data_url"],
    "_extract_data_url": ["block"],
    "_get_backend_read_file_type": ["path"],
    "_harness_profile_for_model": ["model", "spec"],
    "_merge_fs_interrupt_on": ["fs_interrupt_on", "user_interrupt_on"],
    "_passed_skills_sources": ["middleware"],
    "_rewrite_data_url_blocks": ["messages", "path_map"],
    "_validate_excluded_middleware_config": ["profile", "required_classes", "required_names"],
    "_verify_excluded_middleware_coverage": [
        "profile",
        "matched_classes",
        "matched_names",
        "required_classes",
        "required_names",
    ],
    "append_prompt_caching_middleware": ["middleware"],
    "resolve_model": ["model"],
}


def _params(obj: Any) -> list[str]:
    return list(inspect.signature(obj).parameters)


@pytest.mark.parametrize("name", sorted(SIGNATURES))
def test_each_internal_keeps_its_parameters(name: str) -> None:
    assert _params(getattr(deepagents_private, name)) == SIGNATURES[name]


def test_the_remaining_internals_keep_their_shape() -> None:
    from deepagents.middleware.filesystem import FilesystemMiddleware
    from deepagents.middleware.subagents import SubAgentMiddleware

    assert (
        frozenset(  # noqa: SLF001
            {"FilesystemMiddleware", "SubAgentMiddleware"}
        )
        == deepagents_private._REQUIRED_MIDDLEWARE_NAMES
    )
    assert (
        frozenset(  # noqa: SLF001
            {FilesystemMiddleware, SubAgentMiddleware}
        )
        == deepagents_private._REQUIRED_MIDDLEWARE_CLASSES
    )
    tool_exclusion = deepagents_private._ToolExclusionMiddleware  # noqa: SLF001
    assert _params(tool_exclusion.__init__) == ["self", "excluded"]


def test_every_export_is_pinned() -> None:
    shapes = {
        "_REQUIRED_MIDDLEWARE_CLASSES",
        "_REQUIRED_MIDDLEWARE_NAMES",
        "_ToolExclusionMiddleware",
    }
    assert set(deepagents_private.__all__) == set(SIGNATURES) | shapes
