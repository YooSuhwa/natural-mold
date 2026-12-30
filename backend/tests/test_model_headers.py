"""No model is built with ``default_headers``.

LangChain describes a model by its constructor arguments, and debug logs and trace clients
print that description. It hides ``api_key`` but prints a header as it is, so a key in a
header would leave with every run. Headers of a call belong to the transport of the gateway.
"""

from __future__ import annotations

import ast

import pytest

from tests.app_sources import app_sources_with

NAME = "default_headers"


def _uses(source: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if (isinstance(node, ast.keyword) and node.arg == NAME)
        or (isinstance(node, ast.Constant) and node.value == NAME)
        or (isinstance(node, ast.Attribute) and node.attr == NAME)
    ]


@pytest.mark.parametrize(
    ("source", "lines"),
    [
        ("ChatOpenAI(default_headers={'x-api-key': key})\n", [1]),
        ("kwargs = {}\nkwargs['default_headers'] = headers\n", [2]),
        ("client.default_headers.update(token)\n", [1]),
        ("ChatOpenAI(api_key=key)\n# default_headers\n", []),
    ],
)
def test_the_scanner_finds_default_headers(source: str, lines: list[int]) -> None:
    assert _uses(source) == lines


def test_no_model_carries_headers_in_its_description() -> None:
    found = {
        module: lines for module, source in app_sources_with([NAME]) if (lines := _uses(source))
    }
    assert not found, (
        f"{found} sets default_headers. Send the header from app/llm_gateway/transports instead"
    )
