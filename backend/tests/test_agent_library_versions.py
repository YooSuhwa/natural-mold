"""The installed agent libraries are the set Moldy was checked with.

A change here is a decision: rerun the checks in
``docs/design-docs/deepagents-0.7.56-upgrade-evidence.md`` before editing the table.
"""

from __future__ import annotations

from importlib.metadata import version

import pytest


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        ("deepagents", "0.7.56"),
        ("langchain", "1.7.1"),
        ("langchain-core", "1.9.6"),
        ("langgraph", "1.3.6"),
        ("langgraph-prebuilt", "1.2.0"),
        ("langgraph-checkpoint", "4.4.2"),
        ("langgraph-checkpoint-postgres", "3.1.2"),
        ("langchain-anthropic", "1.9.3"),
        ("langchain-google-genai", "4.6.1"),
        ("langchain-openai", "1.2.1"),
        ("openai", "2.30.0"),
    ],
)
def test_agent_library_version(package: str, expected: str) -> None:
    assert version(package) == expected
