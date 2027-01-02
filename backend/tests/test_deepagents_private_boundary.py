"""Only ``app/agent_runtime/deepagents_private.py`` imports Deep Agents internals (D1).

``pyproject.toml`` lets any 0.7 release of Deep Agents in. These tests are what make that
safe: a release that renames, removes or reshapes an internal Moldy relies on fails here,
before any run compiles a graph with it.
"""

from __future__ import annotations

import ast
import inspect
from collections import Counter
from typing import Any

import pytest
from deepagents import SubAgent, create_deep_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from app.agent_runtime import deepagents_private
from tests.app_sources import app_sources_with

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
        module: found
        for module, source in app_sources_with({"deepagents"})
        if module not in ALLOWED and (found := _private_imports(source))
    }
    assert offenders == {}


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
    "_strip_html_comments": ["text"],
    "_validate_excluded_middleware_config": ["profile", "required_classes", "required_names"],
    "_verify_excluded_middleware_coverage": [
        "excluded",
        "matched_classes",
        "matched_names",
        "required_classes",
        "required_names",
    ],
    "append_prompt_caching_middleware": ["middleware"],
    "compiled_subagents": ["graph"],
    "offered_tools": ["graph"],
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
        frozenset({"FilesystemMiddleware", "SubAgentMiddleware"})
        == deepagents_private._REQUIRED_MIDDLEWARE_NAMES
    )
    assert (
        frozenset({FilesystemMiddleware, SubAgentMiddleware})
        == deepagents_private._REQUIRED_MIDDLEWARE_CLASSES
    )
    tool_exclusion = deepagents_private._ToolExclusionMiddleware
    assert _params(tool_exclusion.__init__) == ["self", "excluded"]


def test_the_task_tool_still_shows_the_graphs_it_runs() -> None:
    """The protected checkpointer refuses every team member when this finds none."""
    model = FakeMessagesListChatModel(responses=[AIMessage("done")])
    helper = SubAgent(name="helper", description="h", system_prompt="h", model=model, tools=[])
    graph = create_deep_agent(model=model, subagents=[helper])

    found = deepagents_private.compiled_subagents(graph)

    assert Counter(child.name for child in found) == {"general-purpose": 1, "helper": 1}
    assert all("model" in child.nodes for child in found)
    assert deepagents_private.compiled_subagents(found[0]) == []


def test_every_export_is_pinned() -> None:
    shapes = {
        "_REQUIRED_MIDDLEWARE_CLASSES",
        "_REQUIRED_MIDDLEWARE_NAMES",
        "_ToolExclusionMiddleware",
    }
    assert set(deepagents_private.__all__) == set(SIGNATURES) | shapes
