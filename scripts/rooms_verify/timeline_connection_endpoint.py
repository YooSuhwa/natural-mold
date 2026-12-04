"""Run the native news tool against a loopback HTTP server in a disposable fault trial."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy.engine import make_url

if TYPE_CHECKING:
    from timeline_stack import TimelineStack


FIXTURE_CLIENT_ID = "rooms-connection-probe-client"
FIXTURE_CLIENT_SECRET = "rooms-connection-probe-dummy"  # noqa: S105
_ORIGIN_ENV = "ROOMS_CONNECTION_FIXTURE_ORIGIN"
_PATH = "/v1/search/news.json"
_QUERY = {"query": "Room reports", "display": "1", "start": "1", "sort": "sim"}
_CREDENTIAL_HEADERS = {
    "X-Naver-Client-Id": FIXTURE_CLIENT_ID,
    "X-Naver-Client-Secret": FIXTURE_CLIENT_SECRET,
}


def _loopback_origin(value: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "http"
        or not url.port
        or url.netloc != f"127.0.0.1:{url.port}"
        or url.path
        or url.query
        or url.fragment
    ):
        raise ValueError("Expected the owned loopback news endpoint")
    return value


@dataclass(slots=True)
class NewsEndpoint:
    origin: str
    calls: int = 0
    valid_calls: int = 0

    @property
    def private_markers(self) -> tuple[str, ...]:
        return (self.origin, _PATH, _QUERY["query"], FIXTURE_CLIENT_ID, FIXTURE_CLIENT_SECRET)

    async def receive(self, request: web.Request) -> web.Response:
        self.calls += 1
        if (
            request.method != "GET"
            or request.path != _PATH
            or sorted(request.query.items()) != sorted(_QUERY.items())
            or any(request.headers.getall(k, []) != [v] for k, v in _CREDENTIAL_HEADERS.items())
        ):
            return web.Response(status=400)
        self.valid_calls += 1
        return web.json_response({"total": 17, "items": []})


class _NewsTransport(httpx.AsyncHTTPTransport):
    def __init__(self, origin: str) -> None:
        super().__init__(trust_env=False)
        self.origin = httpx.URL(_loopback_origin(origin))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        original = request.url.copy_with(query=None)
        if (
            request.method != "GET"
            or original != httpx.URL(f"https://openapi.naver.com{_PATH}")
            or sorted(request.url.params.multi_items()) != sorted(_QUERY.items())
            or any(request.headers.get_list(k) != [v] for k, v in _CREDENTIAL_HEADERS.items())
        ):
            raise AssertionError(
                "Unexpected news destination, search parameters or test credential"
            )
        # Preserve the request constructed by the registered tool, including authentication.
        # Only the transport destination changes; no proxy or public DNS lookup is used.
        local = self.origin.copy_with(path=_PATH, query=request.url.query)
        return await super().handle_async_request(
            httpx.Request(
                request.method,
                local,
                headers={k: request.headers[k] for k in _CREDENTIAL_HEADERS},
                extensions=request.extensions,
            )
        )


def _worker_main() -> None:
    from app.agent_runtime import room_news_connection as news
    from app.jobs.worker import main
    from app.outbound.client import outbound_http_client

    db = make_url(os.environ["DATABASE_URL"])
    if not (
        os.environ.get("ROOMS_TIMELINE_FAULTS") == "true"
        and os.environ.get("MOLDY_DISABLE_ENV_FILE") == "true"
        and os.environ.get("E2E_SCRIPTED_MODEL_ENABLED") == "true"
        and os.environ.get("APP_ENV", "dev") == "dev"
        and os.environ.get("CHAT_RUN_EXECUTION") == "worker"
        and "MIGRATION_DATABASE_URL" not in os.environ
        and "ROOMS_FIXTURE_ADMIN_URL" not in os.environ
        and db.get_backend_name() == "postgresql"
        and db.host == "127.0.0.1"
        and db.username == "moldy_gate_web"
        and db.database == f"moldy_e2e_scripted_agui_{db.port}"
    ):
        raise RuntimeError("The news observer requires the unprivileged disposable faults worker")
    origin = _loopback_origin(os.environ[_ORIGIN_ENV])
    if news.outbound_http_client is not outbound_http_client:
        raise AssertionError("The observed news tool must use the standard outbound client")

    def fixture_client(**options: Any) -> httpx.AsyncClient:
        if (
            options.get("https_only") is not True
            or options.get("ssrf_guard") is not True
            or options.get("environment_proxies") is not False
            or options.get("follow_redirects", False) is not False
        ):
            raise AssertionError("The news runner lost its credentialed request safeguards")
        return outbound_http_client(transport=_NewsTransport(origin), **options)

    news.outbound_http_client = fixture_client
    main()


@asynccontextmanager
async def connection_endpoint(stack: TimelineStack) -> AsyncIterator[NewsEndpoint]:
    from work_fixture_seed import _isolated_admin

    _isolated_admin(stack.api_bases[0])
    worker = stack.worker
    if worker.env.get("ROOMS_TIMELINE_FAULTS") != "true" or _ORIGIN_ENV in worker.env:
        raise RuntimeError("A fresh faults worker is required")
    endpoint = NewsEndpoint("")
    app = web.Application()
    app.router.add_route("*", "/{rest:.*}", endpoint.receive)
    server = TestServer(app, host="127.0.0.1")
    try:
        await server.start_server(access_log=None)
        endpoint.origin = _loopback_origin(str(server.make_url("")).rstrip("/"))
        await worker.stop()
        try:
            worker.env[_ORIGIN_ENV] = endpoint.origin
            await worker._start(  # noqa: SLF001 -- same worker lifecycle and native heartbeats
                "worker", ["timeline_connection_endpoint", "--types", ",".join(worker.job_types)]
            )
            yield endpoint
        finally:
            try:
                await worker.stop()
            finally:
                del worker.env[_ORIGIN_ENV]
                await worker.start()
    finally:
        await server.close()


if __name__ == "__main__":
    _worker_main()
