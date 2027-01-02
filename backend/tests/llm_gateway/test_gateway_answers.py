"""A gateway may answer with a stored answer or with another model."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import httpx2
import openai
import pytest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models import BaseChatModel

from app.agent_runtime.lease_model_factory import LeaseModelSpec, create_lease_chat_model
from app.agent_runtime.stream_retry_authority import StreamAttemptDenied, bind_stream_attempt_check
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import Failure, LLMErrorKind, Route, Usage
from app.llm_gateway.gates import LeasePermit, ordinary_permit
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_fork_branch import FORK_SELECTION_KEY
from tests.authz.lease_provider_wire import Wire, guard_for, model_for, one_wire_for_both_paths
from tests.llm_gateway.fakes import ANSWERS, Notes, frame, model

GATEWAY = "https://gateway.example.test/v1"
OPENAI = "https://api.openai.com/v1"
ASKED = "claude-sonnet-5-5"
every_path = pytest.mark.parametrize(
    "leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"]
)
every_answer = pytest.mark.parametrize("stream", [True, False], ids=["stream", "whole"])


def _run(source: str) -> AbstractContextManager[None]:
    """The run that a chat starts for a new message, an edited one or a regenerated answer."""
    forked = {FORK_SELECTION_KEY: None} if source in ("edit", "regenerate") else {}
    run = ConversationRun(
        id=uuid4(),
        conversation_id=uuid4(),
        agent_id=uuid4(),
        user_id=uuid4(),
        tenant_id=uuid4(),
        org_id=uuid4(),
        source=source,
        status="running",
        is_active=True,
        owner_generation=0,
        metadata_json=forked,
    )
    return run_fence_scope(claim_run_owner(run, "worker"))


def _stream(*events: dict[str, Any], headers: dict[str, str] | None = None) -> httpx2.Response:
    lines = [f"data: {json.dumps(event)}\n\n" for event in events]
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream", **(headers or {})},
        text="".join([*lines, "data: [DONE]\n\n"]),
    )


def _answer(body: dict[str, Any], answer: str) -> httpx2.Response:
    if body.get("stream"):
        return _stream(frame(answer))
    return httpx2.Response(200, json=ANSWERS["openai"](answer))


class Store:
    """Answer a request that was seen before with the stored answer, as a gateway does."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.answers: dict[str, str] = {}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        asked = json.dumps(body["messages"])
        fresh = (body.get("cache") or {}).get("no-cache") is True
        if fresh or asked not in self.answers:
            self.answers[asked] = f"답 {len(self.bodies)}"
        return _answer(body, self.answers[asked])


async def _ask(chat: BaseChatModel, stream: bool, text: str = "오늘 할 일은?") -> str:
    if stream:
        return "".join([piece.text async for piece in chat.astream(text)])
    return (await chat.ainvoke(text)).text


@every_path
@every_answer
async def test_only_a_regenerated_answer_is_a_new_one(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool
) -> None:
    async def ask(source: str | None) -> str:
        with _run(source) if source else nullcontext():
            return await _ask(chat, stream)

    with one_wire_for_both_paths(monkeypatch, store := Store()):
        async with model_for(leased, "openai_compatible", GATEWAY, ASKED) as chat:
            assert [await ask("chat"), await ask("chat"), await ask("edit")] == ["답 1"] * 3
            assert await ask("regenerate") == "답 4"
            assert await ask("regenerate") == "답 5"
            assert await ask(None) == "답 5"
    assert [body.get("cache") for body in store.bodies] == [
        None,
        None,
        None,
        {"no-cache": True},
        {"no-cache": True},
        None,
    ]


@every_path
@pytest.mark.parametrize(
    ("provider", "base"),
    [
        ("openai", OPENAI),
        ("openai_compatible", OPENAI),
        ("openai_compatible", "https://eu.api.openai.com/v1"),
        ("openrouter", "https://openrouter.ai/api/v1"),
        ("custom", GATEWAY),
    ],
)
async def test_a_connection_that_is_not_a_gateway_never_gets_the_field(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, provider: str, base: str
) -> None:
    with one_wire_for_both_paths(monkeypatch, store := Store()), _run("regenerate"):
        async with model_for(leased, provider, base) as chat:
            await chat.ainvoke("오늘 할 일은?")
    [body] = store.bodies
    assert "cache" not in body


@every_path
async def test_the_field_is_added_to_what_the_request_already_carries(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str
) -> None:
    async def ask(**extra: Any) -> dict[str, Any]:
        await chat.ainvoke("오늘 할 일은?", **extra)
        return store.bodies[-1]

    kept = {"metadata": {"purpose": "report"}}
    with one_wire_for_both_paths(monkeypatch, store := Store()):
        async with model_for(
            leased, "openai_compatible", GATEWAY, "claude-opus-5-5", reasoning_effort="high"
        ) as chat:
            plain = [await ask(), await ask(extra_body=kept)]
            with _run("regenerate"):
                again = [await ask(), await ask(extra_body=kept)]
    assert again == [body | {"cache": {"no-cache": True}} for body in plain]
    assert plain[0]["output_config"] and plain[1]["metadata"] == kept["metadata"]


@every_path
@every_answer
@pytest.mark.parametrize("name", [ASKED, "gpt-5.6-sol"])
async def test_a_regenerated_answer_over_the_limit_lets_the_agent_summarize(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool, name: str
) -> None:
    asked: list[tuple[str, Any]] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        asked.append((request.url.path, json.loads(request.content).get("cache")))
        error = {"message": "maximum context length is 8192", "code": "context_length_exceeded"}
        return httpx2.Response(400, json={"error": error})

    with one_wire_for_both_paths(monkeypatch, refuse), _run("regenerate"):
        async with model_for(leased, "openai_compatible", GATEWAY, name) as chat:
            with pytest.raises(ContextOverflowError):
                await _ask(chat, stream)
    assert asked == [("/v1/chat/completions", {"no-cache": True}), ("/v1/chat/completions", None)]


class Strict:
    """A server that takes no field it does not know, and may refuse the request as well."""

    def __init__(self, status: int, refusal: str | None = None) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.status, self.refusal = status, refusal

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        error = "unknown field: cache" if "cache" in body else self.refusal
        if error is None:
            return _answer(body, f"답 {len(self.bodies)}")
        return httpx2.Response(self.status, json={"error": {"message": error}})


@every_path
@every_answer
@pytest.mark.parametrize("status", [400, 422])
async def test_a_server_that_rejects_the_field_still_regenerates(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool, status: int
) -> None:
    with one_wire_for_both_paths(monkeypatch, server := Strict(status)):
        async with model_for(leased, "openai_compatible", GATEWAY) as chat:
            assert await _ask(chat, stream) == "답 1"
            with _run("regenerate"):
                assert await _ask(chat, stream) == "답 3"
    plain, rejected, again = server.bodies
    assert again == plain and rejected == plain | {"cache": {"no-cache": True}}


@every_path
@every_answer
@pytest.mark.parametrize("status", [400, 422])
async def test_the_refusal_of_the_plain_request_is_the_one_that_is_reported(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool, status: int
) -> None:
    server = Strict(status, "temperature is out of range")
    with one_wire_for_both_paths(monkeypatch, server), _run("regenerate"):
        async with model_for(leased, "openai_compatible", GATEWAY) as chat:
            with pytest.raises(openai.APIStatusError, match="temperature is out of range") as seen:
                await _ask(chat, stream)
    assert seen.value.status_code == status and len(server.bodies) == 2


@every_path
@every_answer
async def test_a_refusal_for_another_reason_is_not_asked_again_without_the_field(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool
) -> None:
    with one_wire_for_both_paths(monkeypatch, server := Strict(403)), _run("regenerate"):
        async with model_for(leased, "openai_compatible", GATEWAY) as chat:
            with pytest.raises(openai.PermissionDeniedError):
                await _ask(chat, stream)
    assert [body.get("cache") for body in server.bodies] == [{"no-cache": True}]


@every_answer
@pytest.mark.parametrize("refusal", [None, "temperature is out of range"])
async def test_the_second_request_is_a_send_of_its_own_on_the_same_reservation(
    monkeypatch: pytest.MonkeyPatch, stream: bool, refusal: str | None
) -> None:
    notes, server = Notes(), Strict(400, refusal)
    target = Route("openai_compatible", ASKED, "test", GATEWAY)
    with (
        one_wire_for_both_paths(monkeypatch, server),
        _run("regenerate"),
        pytest.raises(openai.BadRequestError) if refusal else nullcontext(),
    ):
        await _ask(model(ledger=notes, route_=target), stream)
    assert len(server.bodies) == 2
    assert [sends for _, sends, _ in notes.opened] == [1, 2] and not notes.abandoned
    rejected, answered = notes.closed
    assert (rejected.state, rejected.final) == ("failed", False)
    assert rejected.failure == Failure(LLMErrorKind.BAD_REQUEST, "no", 400)
    assert (answered.state, answered.final) == ("failed" if refusal else "success", True)


@asynccontextmanager
async def _guarded(path: str, permit: Any, notes: Notes) -> AsyncIterator[BaseChatModel]:
    """The model of an ordinary chat or of a leased run, with the permission that it asks for."""
    if path == "gateway":
        target = Route("openai_compatible", ASKED, "test", GATEWAY)
        yield model(ledger=notes, route_=target, permit_opener=permit)
        return
    guard = replace(guard_for(Wire()), permit_opener=permit)
    spec = LeaseModelSpec("openai_compatible", ASKED, "test", GATEWAY)
    owned = create_lease_chat_model(spec, guard=guard)
    try:
        yield owned.model
    finally:
        await owned.aclose()


every_guard = pytest.mark.parametrize("path", ["gateway", "leased"])


@every_guard
@every_answer
@pytest.mark.parametrize("ended", [StreamAttemptDenied, asyncio.CancelledError])
async def test_nothing_is_sent_again_once_the_run_was_stopped(
    monkeypatch: pytest.MonkeyPatch, path: str, stream: bool, ended: type[BaseException]
) -> None:
    async def check(_prepared: bool) -> None:
        if server.bodies and ended is StreamAttemptDenied:
            raise StreamAttemptDenied
        if server.bodies:
            asked.cancel()
            await asyncio.Event().wait()

    permit = ordinary_permit if path == "gateway" else LeasePermit(Wire())
    notes = Notes()
    with (
        one_wire_for_both_paths(monkeypatch, server := Strict(400)),
        _run("regenerate"),
        bind_stream_attempt_check(check),
    ):
        async with _guarded(path, permit, notes) as chat:
            asked = asyncio.create_task(_ask(chat, stream))
            with pytest.raises(ended):
                await asked
    assert [body.get("cache") for body in server.bodies] == [{"no-cache": True}]
    if path == "gateway":
        assert len(notes.opened) == len(notes.abandoned) == 1


@every_guard
@every_answer
async def test_every_request_has_a_permission_of_its_own(
    monkeypatch: pytest.MonkeyPatch, path: str, stream: bool
) -> None:
    permits, server = Wire(), Strict(400)

    def respond(request: httpx2.Request) -> httpx2.Response:
        permits.events.append(("send",))
        return server(request)

    with one_wire_for_both_paths(monkeypatch, respond), _run("regenerate"):
        async with _guarded(path, permits, Notes()) as chat:
            assert await _ask(chat, stream) == "답 2"
    assert [event[0] for event in permits.events] == ["open", "send", "close"] * 2


@every_answer
async def test_an_agent_that_retries_nothing_still_regenerates(
    monkeypatch: pytest.MonkeyPatch, stream: bool
) -> None:
    target = Route("openai_compatible", ASKED, "test", GATEWAY)
    with one_wire_for_both_paths(monkeypatch, server := Busy(500)), _run("regenerate"):
        chat = model(ledger=Notes(), route_=target, limits=Limits(1, 1))
        with pytest.raises(openai.InternalServerError):
            await _ask(chat, stream, "하나")
        assert await _ask(chat, stream, "둘") == "답 4"
    assert ["cache" in body for body in server.bodies] == [True, False, True, False]


@every_guard
@every_answer
async def test_two_answers_at_once_each_leave_the_field_out_once(
    monkeypatch: pytest.MonkeyPatch, path: str, stream: bool
) -> None:
    server, both = Strict(400), asyncio.Event()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        answer = server(request)
        assert len(server.bodies) <= 4
        if len(server.bodies) == 2:
            both.set()
        await both.wait()
        return answer

    with one_wire_for_both_paths(monkeypatch, cast(Any, respond)), _run("regenerate"):
        async with _guarded(path, ordinary_permit, Notes()) as chat:
            await asyncio.gather(_ask(chat, stream, "하나"), _ask(chat, stream, "둘"))
    assert ["cache" in body for body in server.bodies] == [True, True, False, False]


@every_guard
@every_answer
async def test_the_same_question_asked_twice_at_once_reports_the_refusal_twice(
    monkeypatch: pytest.MonkeyPatch, path: str, stream: bool
) -> None:
    server, first, both = Strict(400, "the input is too long"), asyncio.Event(), asyncio.Event()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        answer = server(request)
        plain = ["cache" in body for body in server.bodies].count(False)
        if plain:
            (first if plain == 1 else both).set()
            await both.wait()
        return answer

    with one_wire_for_both_paths(monkeypatch, cast(Any, respond)), _run("regenerate"):
        async with _guarded(path, ordinary_permit, Notes()) as chat:
            earlier = asyncio.create_task(_ask(chat, stream))
            await first.wait()
            later = asyncio.create_task(_ask(chat, stream))
            errors = await asyncio.gather(earlier, later, return_exceptions=True)
    assert all(isinstance(error, openai.BadRequestError) for error in errors)
    assert ["cache" in body for body in server.bodies] == [True, False, False]


@every_path
@every_answer
async def test_a_refusal_by_policy_is_reported_as_the_provider_gave_it(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool
) -> None:
    sent: list[bool] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        sent.append("cache" in json.loads(request.content))
        error = {"message": "blocked by policy", "code": "content_filter"}
        return httpx2.Response(400, json={"error": error})

    with one_wire_for_both_paths(monkeypatch, refuse), _run("regenerate"):
        async with model_for(leased, "openai_compatible", GATEWAY) as chat:
            with pytest.raises(openai.BadRequestError, match="blocked by policy"):
                await _ask(chat, stream)
    assert sent == [True, False]


@every_path
@every_answer
async def test_a_server_that_does_not_know_the_field_refuses_it_only_once(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool
) -> None:
    with one_wire_for_both_paths(monkeypatch, server := Strict(400)), _run("regenerate"):
        async with model_for(leased, "openai_compatible", GATEWAY) as chat:
            answers = [await _ask(chat, stream, text) for text in ("하나", "둘", "셋")]
    assert answers == ["답 2", "답 3", "답 4"]
    assert ["cache" in body for body in server.bodies] == [True, False, False, False]


class Busy(Strict):
    """A server that first fails at the requests that it would otherwise accept."""

    def __init__(self, *failures: int | None, refusal: str | None = None) -> None:
        super().__init__(400, refusal)
        self.failures = list(failures)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if "cache" in json.loads(request.content) or not self.failures:
            return super().__call__(request)
        self.bodies.append(json.loads(request.content))
        status = self.failures.pop(0)
        if status is None:
            raise httpx2.ConnectTimeout("too slow", request=request)
        return httpx2.Response(status, json={"error": {"message": "busy"}})


@every_answer
@pytest.mark.parametrize("failure", [500, 429, None], ids=["500", "429", "timeout"])
async def test_a_retry_leaves_out_the_field_that_was_just_refused(
    monkeypatch: pytest.MonkeyPatch, stream: bool, failure: int | None
) -> None:
    target = Route("openai_compatible", ASKED, "test", GATEWAY)
    server = Busy(failure, failure)
    with one_wire_for_both_paths(monkeypatch, server), _run("regenerate"):
        chat = model(ledger=Notes(), route_=target)
        assert await _ask(chat, stream, "하나") == "답 4"
        assert await _ask(chat, stream, "둘") == "답 5"
    assert ["cache" in body for body in server.bodies] == [True, False, False, False, False]


@every_answer
@pytest.mark.parametrize("failures", [[], [500]], ids=["at once", "after a retry"])
async def test_a_refusal_for_another_reason_keeps_the_field_for_the_next_answer(
    monkeypatch: pytest.MonkeyPatch, stream: bool, failures: list[int]
) -> None:
    target = Route("openai_compatible", ASKED, "test", GATEWAY)
    server = Busy(*failures, refusal="the input is too long")
    with one_wire_for_both_paths(monkeypatch, server), _run("regenerate"):
        chat = model(ledger=Notes(), route_=target)
        for text in ("하나", "하나", "둘"):
            with pytest.raises(openai.BadRequestError, match="too long"):
                await _ask(chat, stream, text)
    fields = ["cache" in body for body in server.bodies]
    assert fields == [True, False, *[False for _ in failures], True, False, True, False]


KEY = "gateway-key-4821"


async def _answered_by(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    headers: dict[str, str],
    *,
    ending: str,
) -> tuple[Usage | None, str]:
    """The usage on record and the log after a gateway answered with these headers."""

    def respond(_: httpx2.Request) -> httpx2.Response:
        if ending == "whole":
            return httpx2.Response(200, headers=headers, json=ANSWERS["openai"]("답"))
        usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
        billed = frame() | {"choices": [], "usage": usage}
        if ending == "stream":
            return _stream(frame("답"), billed, headers=headers)
        broken = {"error": {"message": "overloaded", "code": 503}}
        return _stream(frame("답"), billed, broken, headers=headers)

    notes = Notes()
    target = Route("openai_compatible", ASKED, KEY, GATEWAY)
    with (
        caplog.at_level(logging.INFO),
        one_wire_for_both_paths(monkeypatch, respond),
        pytest.raises(PartialModelStreamError) if ending == "cut" else nullcontext(),
    ):
        chat = model(ledger=notes, route_=target)
        if ending == "whole":
            await chat.ainvoke("오늘 할 일은?")
        else:
            async for _ in chat.astream("오늘 할 일은?"):
                pass
    return notes.closed[-1].usage, caplog.text


every_ending = pytest.mark.parametrize("ending", ["whole", "stream", "cut"])


@every_ending
async def test_the_model_that_answered_instead_is_on_record(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, ending: str
) -> None:
    headers = {
        "x-litellm-attempted-fallbacks": "2",
        "x-litellm-model-group": "vertex/gemini-3.8-flash",
    }
    usage, log = await _answered_by(monkeypatch, caplog, headers, ending=ending)
    assert usage and usage.response_model == "vertex/gemini-3.8-flash"
    assert "answered with another model" in log and "model=vertex/gemini-3.8-flash" in log


@every_ending
@pytest.mark.parametrize("tried", [None, "0", "many", "-1", "1" * 400])
async def test_an_answer_of_the_model_that_was_asked_is_not_a_replacement(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    ending: str,
    tried: str | None,
) -> None:
    headers = {"x-litellm-model-group": "other-model"}
    if tried is not None:
        headers["x-litellm-attempted-fallbacks"] = tried
    usage, log = await _answered_by(monkeypatch, caplog, headers, ending=ending)
    assert usage and usage.response_model != "other-model"
    assert "another model" not in log


@every_ending
@pytest.mark.parametrize(
    "name",
    [
        "https://internal.example.test/v1",
        "internal.example.test",
        "model@internal.example.test",
        "openai/internal.example.test:4000/gpt",
        "10.1.2.3",
        "10.1.2.3:4000",
        "gateway:4000",
        "sk-proj-Ab3dE6gH9-K2mN5pQ8rS1t-4vW7xY0z",
        f"AIza{'b7Q_-' * 7}",
        f"AKIA{'2B3C' * 4}",
        f"model-{KEY}",
        "arn:aws:bedrock:us-east-1:model/claude",
        "bedrock/arn:aws:bedrock:us-east-1:model/claude",
        "bedrock:us-east-1::foundation-model/claude",
        "provisioned/123456789012/claude",
        "claude-123456789",
        "team-1234-5678-9012/claude",
        "model name with spaces",
        "m" * 101,
        "",
    ],
)
async def test_an_address_or_a_key_in_the_name_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, ending: str, name: str
) -> None:
    headers = {"x-litellm-attempted-fallbacks": "1", "x-litellm-model-group": name}
    usage, log = await _answered_by(monkeypatch, caplog, headers, ending=ending)
    assert "answered with another model" in log and "model=unreadable" in log
    assert usage and (not name or (usage.response_model != name and name not in log))


@pytest.mark.parametrize(
    "name",
    [
        "gemini-3.8-flash",
        "claude-sonnet-5-5",
        "bedrock/us.anthropic.claude-sonnet-5-5-v1:0",
        "ollama/llama3.3:70b",
        "openai/gpt-6.3-astra",
        "models/gemini-2.5-pro@20260801",
        "claude-sonnet-4-5-20250929",
        "gpt-4o-2024-08-06",
        "us.anthropic.claude-3-5-sonnet-20241022-v2:0",
    ],
)
async def test_an_ordinary_model_name_is_kept(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    headers = {"x-litellm-attempted-fallbacks": "1", "x-litellm-model-group": name}
    usage, _ = await _answered_by(monkeypatch, caplog, headers, ending="stream")
    assert usage and usage.response_model == name


async def test_the_record_keeps_the_usage_of_the_answer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    plain, _ = await _answered_by(monkeypatch, caplog, {}, ending="stream")
    headers = {"x-litellm-attempted-fallbacks": "1", "x-litellm-model-group": "other-model"}
    replaced, _ = await _answered_by(monkeypatch, caplog, headers, ending="stream")
    assert plain and replaced == replace(plain, response_model="other-model")
