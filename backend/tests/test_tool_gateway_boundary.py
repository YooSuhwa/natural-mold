from __future__ import annotations

import ast

import pytest

from tests.app_sources import app_sources_with

_DEFINITION_RUNNERS = {"_run", "_runner"}
_EXTERNAL = {
    "DuckDuckGoSearchResults",
    "DuckDuckGoSearchAPIWrapper",
    "scrape_web_page",
    "_find_or_start",
}


def _direct_calls(source: str) -> list[int]:
    nodes = list(ast.walk(ast.parse(source)))
    names = _EXTERNAL.copy()
    definitions: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            definitions.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name.startswith("app.tools.definitions.")
            )
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if node.module == "app.tools.definitions":
                    definitions.add(alias.asname or alias.name)
                if alias.name in _EXTERNAL or (
                    (node.module or "").startswith("app.tools.definitions.")
                    and alias.name in _DEFINITION_RUNNERS
                ):
                    names.add(alias.asname or alias.name)

    def direct(value: ast.expr) -> bool:
        if isinstance(value, ast.Name):
            return value.id in names
        if not isinstance(value, ast.Attribute):
            return False
        return value.attr in _EXTERNAL | {"runner"} or (
            value.attr in _DEFINITION_RUNNERS and ast.unparse(value.value) in definitions
        )

    for node in sorted(nodes, key=lambda n: getattr(n, "lineno", 0)):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value and direct(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            names.update(target.id for target in targets if isinstance(target, ast.Name))
        if isinstance(node, ast.ClassDef) and any(direct(base) for base in node.bases):
            names.add(node.name)
    return [node.lineno for node in nodes if isinstance(node, ast.Call) and direct(node.func)]


@pytest.mark.parametrize(
    "body",
    [
        "definition.runner(context)",
        "request = definition.runner\nrequest(context)",
        "request: Runner = definition.runner\nstart = request\nstart(context)",
        "from app.tools.definitions.web_scraper import scrape_web_page as read\nread(client, url)",
        "from app.tools.definitions.web_scraper import _run as scrape\nscrape(ctx)",
        "from app.tools.definitions.http_request import _runner as send\nsend(ctx)",
        "import app.tools.definitions.http_request as request\nrequest._runner(ctx)",
        "from app.tools.definitions import http_request as request\nrequest._runner(ctx)",
        "client.DuckDuckGoSearchResults()",
        "class Search(DuckDuckGoSearchAPIWrapper): pass\nSearch()",
        "_find_or_start(context, inputs)",
    ],
)
def test_external_dispatch_is_identified(body: str) -> None:
    assert _direct_calls(body)


def test_unrelated_private_runner_is_not_an_external_tool() -> None:
    assert not _direct_calls("import other as task\ntask._runner(ctx)")


def test_registered_http_runner_is_identified() -> None:
    from app.tools.definitions.http_request import definition

    runner = definition.runner
    assert runner is not None
    source = f"from {runner.__module__} import {runner.__name__} as send\nsend(ctx)"
    assert _direct_calls(source)


def test_external_tool_dispatch_goes_through_the_gateway() -> None:
    direct = {
        path: lines
        for path, source in app_sources_with(
            {"runner", "DuckDuckGo", "scrape_web_page", "_find_or_start", "app.tools.definitions."}
        )
        if not path.startswith("tool_gateway/executors/")
        and path != "tools/definitions/web_scraper.py"
        and (lines := _direct_calls(source))
    }
    assert not direct, f"외부 도구 호출을 app/tool_gateway/executors/로 옮기세요. {direct}"
