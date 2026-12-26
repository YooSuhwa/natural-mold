"""Saving an LLM connection empties the model cache while other runs keep streaming."""

import asyncio
import gc
import json
from collections.abc import AsyncIterator, Callable, Iterator

import httpx
import pytest

from app.agent_runtime import model_provider_builders
from app.agent_runtime.model_client_cache import clear_model_cache
from app.agent_runtime.model_factory import create_chat_model


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    clear_model_cache()
    yield
    clear_model_cache()


def _chunk(text: str) -> bytes:
    choice = {"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}
    body = {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [choice],
    }
    return f"data: {json.dumps(body)}\n\n".encode()


class _ObservedClient(httpx.AsyncClient):
    def __init__(self, transport: httpx.MockTransport) -> None:
        super().__init__(transport=transport)
        self.closed = asyncio.Event()

    async def aclose(self) -> None:
        await super().aclose()
        self.closed.set()


class _SlowServer:
    """A model server that waits for ``release`` between its two pieces."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.clients: list[_ObservedClient] = []

    async def _body(self) -> AsyncIterator[bytes]:
        yield _chunk("first ")
        await self.release.wait()
        yield _chunk("second")
        yield b"data: [DONE]\n\n"

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        headers = {"content-type": "text/event-stream"}
        return httpx.Response(200, headers=headers, content=self._body())

    def client(self, **_: object) -> httpx.AsyncClient:
        client = _ObservedClient(transport=httpx.MockTransport(self._answer))
        self.clients.append(client)
        return client


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _SlowServer:
    slow = _SlowServer()
    monkeypatch.setattr(model_provider_builders, "outbound_http_client", slow.client, raising=False)
    monkeypatch.setattr("app.outbound.client.outbound_http_client", slow.client)
    return slow


def _model(name: str = "m"):
    return create_chat_model("openai_compatible", name, "k", "https://model.test/v1")


async def _finish_after(server: _SlowServer, drop: Callable[[], object]) -> list[str]:
    """Do ``drop`` between the two pieces of an answer, then ask the same model again."""
    model = _model()
    pieces = []
    async for piece in model.astream("hi"):
        pieces.append(str(piece.content))
        if piece.content == "first ":
            drop()
            gc.collect()
            server.release.set()
    assert not server.clients[0].is_closed
    pieces += [str(piece.content) async for piece in model.astream("again")]
    return [piece for piece in pieces if piece]


async def test_clearing_the_cache_keeps_a_running_answer_and_its_next_call(
    server: _SlowServer,
) -> None:
    assert await _finish_after(server, clear_model_cache) == ["first ", "second"] * 2


async def test_a_full_cache_keeps_the_model_that_a_run_still_uses(
    server: _SlowServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model_provider_builders, "_MODEL_CACHE_MAXSIZE", 1)
    assert await _finish_after(server, lambda: _model("other")) == ["first ", "second"] * 2


async def test_a_copied_model_keeps_the_connection_of_the_dropped_original(
    server: _SlowServer,
) -> None:
    server.release.set()
    model = _model()
    copied = model.model_copy(update={"metadata": {"moldy_provider": "openai_compatible"}})
    del model
    clear_model_cache()
    gc.collect()
    assert (await copied.ainvoke("hi", stream=True)).content == "first second"


async def test_the_connection_closes_once_nothing_uses_the_dropped_model(
    server: _SlowServer,
) -> None:
    model = _model()
    client = server.clients[0]
    clear_model_cache()
    del model
    gc.collect()
    async with asyncio.timeout(30):
        await client.closed.wait()
    assert client.is_closed


async def test_a_saved_key_makes_a_new_model(server: _SlowServer) -> None:
    first = _model()
    clear_model_cache()
    assert _model() is not first
