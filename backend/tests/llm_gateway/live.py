"""agentgateway itself, the authorization server and a provider that listens on a real port."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import httpx
import uvicorn
import yaml
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from app.config import settings

BACKEND = Path(__file__).resolve().parents[2]
CONFIG = BACKEND.parent / "docker" / "llm-gateway" / "config.yaml"
BINARY = os.environ.get("AGENTGATEWAY_BIN", "")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _check_health(client: httpx.AsyncClient, url: str) -> None:
    while True:
        try:
            if (await client.get(url)).status_code == 200:
                return
        except httpx.HTTPError:
            continue


async def _watch_exit(name: str, process: asyncio.subprocess.Process) -> None:
    code = await process.wait()
    raise RuntimeError(f"{name} exited before readiness (exit code {code})")


async def until_ready(*services: tuple[str, asyncio.subprocess.Process, str]) -> None:
    transport = httpx.AsyncHTTPTransport(retries=2)
    async with asyncio.timeout(90), httpx.AsyncClient(transport=transport) as client:
        pending = {asyncio.create_task(_check_health(client, url)) for _, _, url in services}
        exits = {asyncio.create_task(_watch_exit(name, process)) for name, process, _ in services}
        tasks = pending | exits
        try:
            while pending:
                done, _ = await asyncio.wait(pending | exits, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                pending -= done
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def _openai_chunk(text: str | None, usage: bool = False) -> str:
    choice = {"index": 0, "delta": {"content": text or ""}, "finish_reason": None}
    body: dict[str, Any] = {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-4o-mini",
        "choices": [] if usage else [choice],
    }
    if usage:
        body["usage"] = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
    return f"data: {json.dumps(body)}\n\n"


@dataclass
class LiveProvider:
    """Every provider's wire format. ``statuses`` answers first, one per send."""

    statuses: list[int] = field(default_factory=list)
    seen: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    slow: bool = False
    cut: asyncio.Event = field(default_factory=asyncio.Event)

    async def answer(self, request: Request) -> Response:
        path = request.url.path
        self.seen.append((path, dict(request.headers)))
        body = await request.json()
        if self.statuses:
            return JSONResponse(
                {"error": {"message": "from the provider", "type": "x"}},
                self.statuses.pop(0),
                headers={"x-request-id": "provider-1", "x-moldy-authz": "denied"},
            )
        if body.get("stream"):
            return StreamingResponse(self._stream(request), media_type="text/event-stream")
        return JSONResponse(self._body(path))

    async def _stream(self, request: Request) -> AsyncIterator[str]:
        try:
            for piece in ("재고는 ", "37개"):
                yield _openai_chunk(piece)
            if self.slow:
                await self.cut.wait()
            yield _openai_chunk(None, usage=True)
            yield "data: [DONE]\n\n"
        finally:
            self.cut.set()

    @staticmethod
    def _body(path: str) -> dict[str, Any]:
        if path.endswith("/embeddings"):
            row = {"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}
            usage = {"prompt_tokens": 3, "total_tokens": 3}
            return {"object": "list", "model": "text-embedding-3-small", "data": [row]} | {
                "usage": usage
            }
        if path.endswith("/responses"):
            text = {"type": "output_text", "text": "37개", "annotations": []}
            item = {"type": "message", "id": "ms", "role": "assistant", "status": "completed"}
            return {
                "id": "r",
                "object": "response",
                "created_at": 1,
                "status": "completed",
                "model": "gpt-4o-mini",
                "output": [item | {"content": [text]}],
                "usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
            }
        if path.endswith("/messages"):
            return {
                "id": "m",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-6",
                "content": [{"type": "text", "text": "37개"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 4},
            }
        if "generateContent" in path:
            parts = {"content": {"role": "model", "parts": [{"text": "37개"}]}}
            usage = {"promptTokenCount": 10, "candidatesTokenCount": 4, "totalTokenCount": 14}
            return {"candidates": [parts | {"finishReason": "STOP"}], "usageMetadata": usage}
        message = {"role": "assistant", "content": "37개"}
        return {
            "id": "c",
            "object": "chat.completion",
            "created": 1,
            "model": "gpt-4o-mini",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        }


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        self.ready.set()


@asynccontextmanager
async def serving(app: Any) -> AsyncIterator[int]:
    server = _Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(30):
            await server.ready.wait()
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        server.force_exit = True
        await task


@dataclass
class Stack:
    url: str
    provider: LiveProvider
    gateway: asyncio.subprocess.Process
    authz: asyncio.subprocess.Process
    authz_url: str
    gateway_secret: str
    logs: Path

    def log_text(self) -> str:
        return "".join(path.read_text() for path in self.logs.glob("*.log"))


async def access_trace(log: TextIO, path: str) -> str | None:
    """Read the next successful POST for this path without including log contents in failures."""
    async with asyncio.timeout(30):
        line = ""
        while True:
            line += await asyncio.to_thread(log.readline)
            if not line.endswith("\n"):
                continue
            row = json.loads(line)
            line = ""
            if (
                row.get("http.method") == "POST"
                and row.get("http.path") == path
                and row.get("http.status") == 200
            ):
                return row.get("trace.id")


def shipped_config(folder: Path, *, port: int, ready: int, authz: int, provider: int) -> Path:
    """The file that Compose mounts. Only addresses change, and TLS to the provider is off."""
    config = yaml.safe_load(CONFIG.read_text())
    config["config"] |= {"readinessAddr": f"127.0.0.1:{ready}", "statsAddr": "off"}
    config["config"]["connectionTerminationDeadline"] = "1s"
    config["gateways"]["default"]["port"] = port
    for route in config["routes"]:
        check = route["policies"]["extAuthz"]
        check["host"] = f"127.0.0.1:{authz}"
        check["policies"]["backendAuth"]["key"]["value"]["file"] = str(folder / "authz-secret")
        route["backends"][0]["ai"]["hostOverride"] = f"127.0.0.1:{provider}"
    target = folder / "config.yaml"
    target.write_text(yaml.safe_dump(config))
    return target


@asynccontextmanager
async def live_stack(
    folder: Path, database_url: str, *, upstream: int | None = None
) -> AsyncIterator[Stack]:
    """``upstream`` is the port of a provider that a test runs in place of ``LiveProvider``."""
    provider = LiveProvider()
    app = Starlette(routes=[Route("/{path:path}", provider.answer, methods=["POST"])])
    gateway_secret = secrets.token_urlsafe(48)
    (folder / "authz-secret").write_text(gateway_secret)
    port, ready, authz_port = free_port(), free_port(), free_port()
    async with serving(app) as provider_port:
        config = shipped_config(
            folder, port=port, ready=ready, authz=authz_port, provider=upstream or provider_port
        )
        with (folder / "authz.log").open("w") as authz_log, (folder / "agw.log").open("w") as log:
            authz = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "app.llm_authz",
                cwd=BACKEND,
                stdout=authz_log,
                stderr=authz_log,
                env=os.environ
                | {
                    "DATABASE_URL": database_url,
                    "DB_RLS_ENABLED": "true",
                    "ENCRYPTION_KEYS": settings.encryption_keys,
                    "LLM_AUTHZ_TOKEN_SECRET": settings.llm_authz_token_secret,
                    "LLM_AUTHZ_GATEWAY_SECRET": gateway_secret,
                    "LLM_AUTHZ_PORT": str(authz_port),
                },
            )
            gateway = await asyncio.create_subprocess_exec(
                BINARY,
                "-f",
                str(config),
                stdout=log,
                stderr=log,
                env=os.environ | {"RUST_LOG": "info", "LOG_FORMAT": "json"},
            )
            try:
                await until_ready(
                    ("llm-authz", authz, f"http://127.0.0.1:{authz_port}/readyz"),
                    ("agentgateway", gateway, f"http://127.0.0.1:{ready}/healthz/ready"),
                )
                yield Stack(
                    f"http://127.0.0.1:{port}",
                    provider,
                    gateway,
                    authz,
                    f"http://127.0.0.1:{authz_port}",
                    gateway_secret,
                    folder,
                )
            finally:
                for process in (gateway, authz):
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
