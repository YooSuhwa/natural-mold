"""A gateway may answer with a stored answer or with another model."""

from __future__ import annotations

import json
import logging
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models import BaseChatModel

from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.llm_gateway.contracts import Route, Usage
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_fork_branch import FORK_SELECTION_KEY
from tests.authz.lease_provider_wire import model_for, one_wire_for_both_paths
from tests.llm_gateway.fakes import ANSWERS, Notes, frame, model

GATEWAY = "https://gateway.example.test/v1"
OPENAI = "https://api.openai.com/v1"
ASKED = "claude-sonnet-5-5"
every_path = pytest.mark.parametrize(
    "leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"]
)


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
        answer = self.answers[asked]
        if body.get("stream"):
            return _stream(frame(answer))
        return httpx2.Response(200, json=ANSWERS["openai"](answer))


async def _ask(chat: BaseChatModel, stream: bool) -> str:
    if stream:
        return "".join([piece.text async for piece in chat.astream("오늘 할 일은?")])
    return (await chat.ainvoke("오늘 할 일은?")).text


@every_path
@pytest.mark.parametrize("stream", [True, False], ids=["stream", "whole"])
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
@pytest.mark.parametrize("stream", [True, False], ids=["stream", "whole"])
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
    assert asked == [("/v1/chat/completions", {"no-cache": True})]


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
