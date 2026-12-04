"""Temporarily reject one room membership write between the private API and real OpenFGA."""

import asyncio
import json
import socket
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from threading import Lock
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, web
from multidict import CIMultiDictProxy
from yarl import URL

_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def _headers(headers: CIMultiDictProxy[str]) -> list[tuple[str, str]]:
    # The receiving HTTP implementation computes the host, transfer framing and length.
    skip = _HOP_HEADERS | {"host", "content-length"}
    for header in headers.getall("Connection", []):
        skip.update(item.strip().lower() for item in header.split(","))
    return [(key, value) for key, value in headers.items() if key.lower() not in skip]


class RoomWriteDelay:
    def __init__(self, url: str) -> None:
        self.url = url
        self._lock = Lock()
        self._target: tuple[str, str] | None = None
        self._denied = 0

    @property
    def denied_count(self) -> int:
        with self._lock:
            return self._denied

    def arm(self, user_id: str, room_id: str) -> None:
        with self._lock:
            self._target = (f"user:{user_id}", f"room:{room_id}")

    def release(self) -> None:
        with self._lock:
            self._target = None

    def deny_write(self, body: bytes) -> bool:
        try:
            writes = json.loads(body)["writes"]["tuple_keys"]
        except (TypeError, ValueError, KeyError):
            return False
        if not isinstance(writes, list):
            return False
        with self._lock:
            if self._target is None:
                return False
            for item in writes:
                if (
                    isinstance(item, dict)
                    and item.get("relation") == "member"
                    and (item.get("user"), item.get("object")) == self._target
                ):
                    self._denied += 1
                    return True
            return False


async def _serve(
    listener: socket.socket,
    origin: str,
    store_id: str,
    fault: RoomWriteDelay,
    ready: Future[None],
    stop: Future[None],
) -> None:
    write_path = f"/stores/{store_id}/write"
    async with ClientSession(
        auto_decompress=False,
        timeout=ClientTimeout(total=8),
        cookie_jar=DummyCookieJar(),
        skip_auto_headers={"Accept", "Accept-Encoding", "User-Agent", "Content-Type"},
    ) as client:

        async def forward(req: web.Request) -> web.Response:
            body = await req.read()
            if req.method == "POST" and req.path == write_path and fault.deny_write(body):
                return web.json_response(
                    {"code": "internal_error", "message": "Membership write temporarily delayed"},
                    status=503,
                )
            location = URL(origin + req.rel_url.raw_path_qs, encoded=True)
            try:
                async with client.request(
                    req.method,
                    location,
                    data=body or None,
                    headers=_headers(req.headers),
                    allow_redirects=False,
                ) as response:
                    return web.Response(
                        status=response.status,
                        headers=_headers(response.headers),
                        body=await response.read(),
                    )
            except (ClientError, TimeoutError):
                return web.json_response(
                    {"code": "internal_error", "message": "Upstream unavailable"}, status=502
                )

        app = web.Application(client_max_size=0)
        app.router.add_route("*", "/{path:.*}", forward)
        server = web.AppRunner(app, access_log=None, auto_decompress=False, shutdown_timeout=10)
        await server.setup()
        try:
            await web.SockSite(server, listener).start()
            ready.set_result(None)
            await asyncio.wrap_future(stop)
        finally:
            await server.cleanup()


@contextmanager
def delay_room_write(upstream_fga_url: str, store_id: str) -> Iterator[RoomWriteDelay]:
    """Serve OpenFGA traffic on an allocated loopback port until the verifier exits."""
    origin = urlsplit(upstream_fga_url)
    if (
        origin.scheme != "http"
        or origin.hostname not in {"127.0.0.1", "::1", "localhost"}
        or origin.port is None
        or origin.username is not None
        or origin.password is not None
        or origin.path not in ("", "/")
        or origin.query
        or origin.fragment
    ):
        raise ValueError("An explicit loopback HTTP origin is required")
    with (
        socket.socket() as listener,
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="room-fga") as executor,
    ):
        listener.bind(("127.0.0.1", 0))
        listener.setblocking(False)
        fault = RoomWriteDelay(f"http://127.0.0.1:{listener.getsockname()[1]}")
        ready: Future[None] = Future()
        stop: Future[None] = Future()
        active = executor.submit(
            asyncio.run,
            _serve(listener, upstream_fga_url.rstrip("/"), store_id, fault, ready, stop),
        )
        try:
            wait((ready, active), return_when=FIRST_COMPLETED)
            if active.done():
                active.result()
                raise RuntimeError("The OpenFGA forwarding server exited before readiness")
            yield fault
        finally:
            stop.set_result(None)
            active.result()
