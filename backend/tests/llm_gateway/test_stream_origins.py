"""Only known SSE failures from an approved gateway can authorize another send."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx2
import openai
import pytest
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import NodeCancelledError

from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.stream_retry_authority import StreamAttemptDenied, model_attempt_scope
from app.agent_runtime.stream_retry_policy import PartialModelStreamError, delegation_retry_stopped
from app.config import settings
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import LLMErrorKind
from app.llm_gateway.middleware import RouteFallbackMiddleware, invoke_with_fallback
from tests.llm_gateway.fakes import Notes, Provider, frame, model, route

PRIMARY = "gateway.test"
BACKUP = "fallback.test"
TIMEOUT = "bad response status code 504"
LIMIT = "Concurrency limit exceeded for user, please retry later"


def event(message: str, **details: object) -> dict[str, Any]:
    return {"error": {"message": message, "type": "openai_error", **details}}


@pytest.fixture(autouse=True)
def approved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_stream_retry_providers", {"openai"})
    monkeypatch.setattr(
        settings,
        "chat_stream_retry_origins",
        {"openai": [f"https://{PRIMARY}", f"https://{BACKUP}"]},
    )


def endpoint(host: str = PRIMARY, **options: Any) -> Any:
    return model(route_=route(base_url=f"https://{host}/v1"), **options)


async def ask(primary: Any, *fallbacks: Any) -> str:
    async def send(candidate: Any) -> str:
        return "".join([chunk.text async for chunk in candidate.astream("확인해 주세요.")])

    return await invoke_with_fallback(primary, list(fallbacks), send)


@pytest.mark.parametrize(
    ("message", "limit", "kind"),
    [
        (TIMEOUT, 2, LLMErrorKind.TIMEOUT),
        ("504 Gateway Time-out", 2, LLMErrorKind.TIMEOUT),
        (LIMIT, 3, LLMErrorKind.RATE_LIMIT),
    ],
)
async def test_stream_status_uses_its_route_limit_then_an_approved_backup(
    monkeypatch: pytest.MonkeyPatch, message: str, limit: int, kind: LLMErrorKind
) -> None:
    notes = Notes()
    wire = Provider(*([[event(message)]] * limit), [frame("완료")]).install(monkeypatch)
    answer = await ask(endpoint(ledger=notes), endpoint("unknown.test"), endpoint(BACKUP))
    assert answer == "완료"
    assert wire.hosts == [PRIMARY] * limit + [BACKUP]
    assert all(outcome.failure and outcome.failure.kind == kind for outcome in notes.closed)


@pytest.mark.parametrize(
    "error",
    [
        event("Unsupported response format"),
        event("unknown", code=504),
        event(TIMEOUT, code=429),
        event(TIMEOUT, type="invalid_request_error"),
        event(TIMEOUT, param="input"),
    ],
)
async def test_unknown_or_inconsistent_stream_errors_do_not_retry_or_switch(
    monkeypatch: pytest.MonkeyPatch, error: dict[str, Any]
) -> None:
    wire = Provider([error], [frame("금지")]).install(monkeypatch)
    with pytest.raises(openai.APIError):
        await ask(endpoint(), endpoint(BACKUP))
    assert wire.hosts == [PRIMARY]


@pytest.mark.parametrize("change", ["unapproved", "opted_out", "unpinned", "moved", "resource"])
async def test_origin_must_match_the_bound_sdk_and_resource_before_retry(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    wire = Provider([event(TIMEOUT)], [frame("금지")]).install(monkeypatch)
    primary = endpoint("unknown.test" if change == "unapproved" else PRIMARY)
    if change == "unpinned":
        primary._lease_guard = replace(primary._lease_guard, client_base_url=None)
    if change == "opted_out":
        monkeypatch.setattr(settings, "chat_stream_retry_providers", set())
    if change == "moved":
        primary.root_async_client.base_url = f"https://{BACKUP}/v1"
    if change == "resource":
        primary.async_client = endpoint(BACKUP).async_client
    with pytest.raises(openai.APIError):
        await ask(primary, endpoint(BACKUP))
    expected = {"moved": BACKUP, "resource": BACKUP, "unapproved": "unknown.test"}
    assert wire.hosts == [expected.get(change, PRIMARY)]


async def test_redirected_error_even_on_another_approved_origin_is_not_replayed() -> None:
    guard = endpoint()._lease_guard
    notes = Notes()
    guard = replace(guard, ledger=notes)
    request = httpx2.Request("POST", f"https://{BACKUP}/v1/chat/completions")

    async def stream() -> AsyncIterator[Any]:
        raise openai.APIError(TIMEOUT, request, body=event(TIMEOUT)["error"])
        yield

    with pytest.raises(openai.APIError):
        async for _ in guard.stream(stream, current_base_url=lambda: f"https://{PRIMARY}/v1"):
            pass
    assert notes.opened == [("openai", 1, 1)]


@pytest.mark.parametrize(
    "change",
    ["source_revoked", "destination_revoked", "source_moved", "destination_moved", "resource"],
)
async def test_recheck_both_endpoints_after_permission_and_before_switching(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    wire = Provider([event(TIMEOUT)], [frame("금지")]).install(monkeypatch)
    primary = endpoint(limits=Limits(per_route=1))

    @asynccontextmanager
    async def on_permission(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        if change.endswith("_revoked"):
            other = BACKUP if change.startswith("source") else PRIMARY
            monkeypatch.setattr(
                settings, "chat_stream_retry_origins", {"openai": [f"https://{other}"]}
            )
        elif change == "resource":
            backup.async_client = endpoint("unknown.test").async_client
        else:
            target = primary if change.startswith("source") else backup
            target.root_async_client.base_url = "https://unknown.test/v1"
        yield

    backup = endpoint(BACKUP, permit_opener=on_permission)
    with pytest.raises(openai.APIError):
        await ask(primary, backup)
    assert wire.hosts == [PRIMARY]


@pytest.mark.parametrize("change", ["denied", "cancelled", "revoked"])
async def test_preflight_records_only_the_preceding_send(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    name = "app.agent_runtime.stream_retry_policy"
    caplog.set_level(logging.INFO, logger=name)
    wire = Provider([event(TIMEOUT)], [frame("금지")]).install(monkeypatch)

    async def pause(_seconds: float) -> None:
        if change == "cancelled":
            raise asyncio.CancelledError
        if change == "denied":
            raise StreamAttemptDenied()
        monkeypatch.setattr(settings, "chat_stream_retry_origins", {})

    errors = {
        "denied": StreamAttemptDenied,
        "cancelled": asyncio.CancelledError,
        "revoked": openai.APIError,
    }
    with pytest.raises(errors[change]):
        await ask(endpoint(sleep=pause), endpoint(BACKUP))
    assert wire.hosts == [PRIMARY]
    state = "cancelled" if change == "cancelled" else "denied"
    assert [row.getMessage() for row in caplog.records if row.name == name] == [
        f"model_stream_attempt attempt=1 output_started=False outcome={state}"
    ]


async def test_graph_preserves_cancellation_raised_by_the_retry_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Provider([event(TIMEOUT)], [frame("금지")]).install(monkeypatch)

    @asynccontextmanager
    async def authorize(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        if wire.sent:
            raise asyncio.CancelledError
        yield

    graph = create_agent(
        model=endpoint(permit_opener=authorize),
        middleware=[RouteFallbackMiddleware([endpoint(BACKUP)])],
        checkpointer=InMemorySaver(),
    )
    with pytest.raises(NodeCancelledError) as caught:
        async for _ in graph.astream(
            {"messages": [HumanMessage(content="확인해 주세요.")]},
            {"configurable": {"thread_id": "retry-authority"}},
            stream_mode="messages",
            durability="sync",
        ):
            pass
    assert isinstance(caught.value.__cause__, asyncio.CancelledError)
    assert delegation_retry_stopped(caught.value)
    assert wire.hosts == [PRIMARY]


async def test_external_task_cancel_during_backoff_stays_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Provider([event(TIMEOUT)], [frame("금지")]).install(monkeypatch)
    waiting = asyncio.Event()

    async def pause(_seconds: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    with model_attempt_scope(None, 2):
        task = asyncio.create_task(ask(endpoint(sleep=pause), endpoint(BACKUP)))
    async with asyncio.timeout(30):
        await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    assert wire.hosts == [PRIMARY]


@pytest.mark.parametrize("status", [429, 504, 403])
async def test_http_status_does_not_require_stream_frame_opt_in(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    monkeypatch.setattr(settings, "chat_stream_retry_origins", {})
    limit = {429: 3, 504: 2, 403: 1}[status]
    wire = Provider(*([status] * limit), [frame("완료")]).install(monkeypatch)
    assert await ask(endpoint(), endpoint(BACKUP)) == "완료"
    assert wire.hosts == [PRIMARY] * limit + [BACKUP]


@pytest.mark.parametrize(
    "chunk",
    [
        frame("부분"),
        frame(
            tool_calls=[
                {
                    "index": 0,
                    "id": "t",
                    "type": "function",
                    "function": {"name": "read", "arguments": "{"},
                }
            ]
        ),
    ],
)
async def test_in_band_error_after_text_or_tool_output_never_replays(
    monkeypatch: pytest.MonkeyPatch, chunk: dict[str, Any]
) -> None:
    wire = Provider([chunk, event(TIMEOUT)], [frame("금지")]).install(monkeypatch)
    with pytest.raises(PartialModelStreamError):
        await ask(endpoint(), endpoint(BACKUP))
    assert wire.hosts == [PRIMARY]


@pytest.mark.parametrize(
    ("message", "code"), [(TIMEOUT, "provider_timeout"), (LIMIT, "provider_rate_limited")]
)
@pytest.mark.parametrize("approved_origin", [True, False])
async def test_only_verified_stream_status_guides_a_manual_retry(
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    code: str,
    approved_origin: bool,
) -> None:
    Provider([event(message)]).install(monkeypatch)
    with pytest.raises(openai.APIError) as caught:
        await ask(endpoint(PRIMARY if approved_origin else "unverified.test"))
    assert run_error_code(caught.value, "stream_error") == (
        code if approved_origin else "provider_failed"
    )


async def test_stream_filters_every_candidate_before_skipping_a_cooling_key(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    from uuid import uuid4

    from app.llm_gateway.contracts import Failure
    from app.llm_gateway.health import RouteHealth
    from tests.conftest import TestSession

    health = RouteHealth(TestSession)
    cooling = route(base_url=f"https://{BACKUP}/v1", credential_id=uuid4())
    for _ in range(5):
        await health.record(cooling, Failure(LLMErrorKind.AUTH, status=401))
    wire = Provider([event(TIMEOUT)], [event(TIMEOUT)], [frame("완료")]).install(monkeypatch)
    answer = await ask(
        endpoint(health=health),
        model(route_=cooling, health=health),
        endpoint("unlisted.test", health=health),
        endpoint(BACKUP, health=health),
    )
    assert answer == "완료"
    assert wire.hosts == [PRIMARY, PRIMARY, BACKUP]
