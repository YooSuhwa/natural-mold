"""A gateway may answer with a stored answer."""

from __future__ import annotations

import json
from contextlib import AbstractContextManager, nullcontext
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_fork_branch import FORK_SELECTION_KEY
from tests.authz.lease_provider_wire import model_for, one_wire_for_both_paths
from tests.llm_gateway.fakes import ANSWERS, frame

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


def _stream(*events: dict[str, Any], headers: dict[str, str] | None = None) -> httpx.Response:
    lines = [f"data: {json.dumps(event)}\n\n" for event in events]
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream", **(headers or {})},
        text="".join([*lines, "data: [DONE]\n\n"]),
    )


class Store:
    """Answer a request that was seen before with the stored answer, as a gateway does."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.answers: dict[str, str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        asked = json.dumps(body["messages"])
        fresh = (body.get("cache") or {}).get("no-cache") is True
        if fresh or asked not in self.answers:
            self.answers[asked] = f"답 {len(self.bodies)}"
        answer = self.answers[asked]
        if body.get("stream"):
            return _stream(frame(answer))
        return httpx.Response(200, json=ANSWERS["openai"](answer))


@every_path
@pytest.mark.parametrize("stream", [True, False], ids=["stream", "whole"])
async def test_only_a_regenerated_answer_is_a_new_one(
    monkeypatch: pytest.MonkeyPatch, leased: bool | str, stream: bool
) -> None:
    async def ask(source: str | None) -> str:
        with _run(source) if source else nullcontext():
            if stream:
                return "".join([piece.text async for piece in chat.astream("오늘 할 일은?")])
            return (await chat.ainvoke("오늘 할 일은?")).text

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
