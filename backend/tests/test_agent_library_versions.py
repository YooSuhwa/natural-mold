"""The installed agent libraries are the set Moldy was checked with.

A change here is a decision: rerun the checks in
``docs/design-docs/langchain-openai-1.8-upgrade-evidence.md`` before editing the table.
"""

from __future__ import annotations

import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest
from packaging.requirements import Requirement


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        ("deepagents", "0.7.58"),
        ("langchain", "1.7.1"),
        ("langchain-core", "1.9.8"),
        ("langgraph", "1.3.6"),
        ("langgraph-prebuilt", "1.2.0"),
        ("langgraph-checkpoint", "4.4.2"),
        ("langgraph-checkpoint-postgres", "3.3.0"),
        ("langchain-anthropic", "1.9.3"),
        ("langchain-google-genai", "4.6.1"),
        ("langchain-openai", "1.8.11"),
        ("openai", "3.76.1"),
    ],
)
def test_agent_library_version(package: str, expected: str) -> None:
    assert version(package) == expected


@pytest.mark.parametrize(
    ("package", "supported", "incompatible"),
    [("langchain", "1.7.1", "1.8.0"), ("langgraph", "1.3.6", "1.4.0")],
)
def test_a_dependency_refresh_excludes_the_next_incompatible_release(
    package: str, supported: str, incompatible: str
) -> None:
    with (Path(__file__).parents[1] / "pyproject.toml").open("rb") as source:
        dependencies = tomllib.load(source)["project"]["dependencies"]
    specifiers = {req.name: req.specifier for req in map(Requirement, dependencies)}
    assert supported in specifiers[package]
    assert incompatible not in specifiers[package]
