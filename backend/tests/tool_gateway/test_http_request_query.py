from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.outbound.client import outbound_http_client
from app.tools.definitions.http_request import definition
from app.tools.domain import ToolRunContext

pytestmark = pytest.mark.asyncio
ORIGIN = "https://directory.example.com"


async def _request(
    path: str,
    parameters: dict[str, Any],
    *,
    credential: str | None = None,
    values: dict[str, str] | None = None,
) -> httpx.Request:
    sent: httpx.Request | None = None

    def record(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent = request
        return httpx.Response(200, json={"ok": True})

    async with outbound_http_client(transport=httpx.MockTransport(record)) as client:
        context = ToolRunContext(
            parameters={"method": "GET", "url": ORIGIN + path, **parameters},
            http_client=client,
            credential_definition_key=credential,
            credentials=values,
        )
        assert definition.runner is not None
        await definition.runner(context)
    assert sent is not None
    return sent


@pytest.mark.parametrize(
    "parameters",
    [{}, {"query_params": {}}, {"query_params": "{}"}],
    ids=["omitted", "empty-object", "empty-json"],
)
async def test_empty_parameters_preserve_the_original_url_query(parameters: dict[str, Any]) -> None:
    path = "/rates?tag=east&empty=&tag=west&label=A%2BB%20C&flag"
    sent = await _request(path, parameters)
    assert sent.url.raw_path == path.encode()


async def test_query_parameters_without_a_url_query_reach_the_destination() -> None:
    sent = await _request("/rates", {"query_params": {"region": ["인천", "광주"], "page": 2}})
    assert sent.url.params.get_list("region") == ["인천", "광주"]
    assert sent.url.params["page"] == "2"


@pytest.mark.parametrize("as_json", [False, True], ids=["object", "json"])
async def test_explicit_parameters_replace_only_matching_url_keys(as_json: bool) -> None:
    fields = {"region": ["인천", "광주"], "page": 2}
    sent = await _request(
        "/rates?tag=east&region=old&empty=&tag=west&region=older&label=A%2BB%20C",
        {"query_params": json.dumps(fields) if as_json else fields},
    )
    assert sent.url.params.get_list("tag") == ["east", "west"]
    assert sent.url.params["empty"] == ""
    assert sent.url.params["label"] == "A+B C"
    assert sent.url.params.get_list("region") == ["인천", "광주"]
    assert sent.url.params["page"] == "2"


@pytest.mark.parametrize(
    ("credential", "values", "header", "expected"),
    [
        ("http_bearer", {"token": "local-example"}, "Authorization", "Bearer local-example"),
        (
            "http_api_key",
            {"header_name": "X-Branch", "api_key": "local-example"},
            "X-Branch",
            "local-example",
        ),
        ("http_basic", {"username": "a", "password": "b"}, "Authorization", "Basic YTpi"),
    ],
    ids=["bearer", "api-key", "basic"],
)
async def test_authentication_keeps_repeated_values_from_both_sources(
    credential: str, values: dict[str, str], header: str, expected: str
) -> None:
    sent = await _request(
        "/rates?source=branch&tag=A&tag=B&page=old",
        {"query_params": {"region": ["north", "west"], "page": 2}},
        credential=credential,
        values=values,
    )
    assert sent.headers[header] == expected
    assert sent.url.params["source"] == "branch"
    assert sent.url.params.get_list("tag") == ["A", "B"]
    assert sent.url.params.get_list("region") == ["north", "west"]
    assert sent.url.params.get_list("page") == ["2"]
