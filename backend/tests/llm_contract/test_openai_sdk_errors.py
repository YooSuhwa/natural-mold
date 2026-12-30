"""What the OpenAI SDK and LangChain pass on must keep the meaning Moldy acts on."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import openai
import pytest
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.runtime_agent_builder import build_agent
from app.llm_gateway.contracts import LLMErrorKind
from app.llm_gateway.errors import classify
from app.services.model_test import _classify
from tests.authz.lease_provider_wire import model_for, one_wire_for_both_paths

BASE_URL = "https://gateway.example.test/v1"
every_path = pytest.mark.parametrize(
    "leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"]
)


@tool
def look_up(query: str) -> str:
    """Look something up."""
    return query


@every_path
@pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
@pytest.mark.parametrize(
    "error",
    [
        {
            "message": "This model's maximum context length is 128000 tokens.",
            "type": "invalid_request_error",
            "code": "context_length_exceeded",
        },
        {
            "message": "Provider returned error",
            "code": 400,
            "metadata": {"raw": '{"error": {"code": "context_length_exceeded"}}'},
        },
    ],
    ids=["openai", "openrouter"],
)
async def test_a_prompt_over_the_limit_lets_the_agent_summarize(
    error: dict[str, Any], stream: bool, leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent shortens the conversation only when it catches this kind of error."""

    def refuse(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json={"error": error})

    async def ask(model: BaseChatModel) -> None:
        if not stream:
            await model.ainvoke("hi")
            return
        async for _ in model.astream("hi"):
            pass

    with one_wire_for_both_paths(monkeypatch, refuse):
        async with model_for(leased, "openai_compatible", BASE_URL) as model:
            with pytest.raises(ContextOverflowError) as failed:
                await ask(model)
    assert classify(failed.value).kind is LLMErrorKind.CONTEXT


@every_path
async def test_a_gateway_that_takes_less_than_the_saved_limit_gets_a_summary(
    leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused: list[int] = []
    taken: list[list[dict[str, Any]]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        size = len(str(body["messages"]))
        if size > 600_000:
            refused.append(size)
            error = {"message": "too long", "code": "context_length_exceeded"}
            return httpx2.Response(400, json={"error": error})
        taken.append(body["messages"])
        whole = {"role": "assistant", "content": f"{len(taken)}번째 답"}
        choice = {"index": 0, "message": whole, "finish_reason": "stop"}
        kind = {"id": "chatcmpl-1", "object": "chat.completion", "created": 1}
        return httpx2.Response(200, json={**kind, "model": body["model"], "choices": [choice]})

    asked = [HumanMessage(f"{n}번째 질문 " + "가나다라 " * 20_000) for n in range(8)]
    history = [m for question in asked for m in (question, AIMessage("확인했습니다."))]
    with one_wire_for_both_paths(monkeypatch, answer):
        async with model_for(
            leased, "openai_compatible", BASE_URL, context_window=1_000_000
        ) as model:
            graph = build_agent(model, [], "System", checkpointer=InMemorySaver())
            result = await graph.ainvoke(
                {"messages": [*history, HumanMessage("이어서 답해 주세요")]},
                {"configurable": {"thread_id": "smaller-limit"}},
                durability="sync",
            )
    assert len(refused) == 1
    assert result["messages"][-1].text == f"{len(taken)}번째 답"
    assert "1번째 답" in str(taken[-1]) and "이어서 답해 주세요" in str(taken[-1])
    assert "0번째 질문" not in str(taken[-1])


@every_path
async def test_another_bad_request_is_not_a_long_conversation(
    leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json={"error": {"message": "bad tool", "code": "invalid"}})

    with one_wire_for_both_paths(monkeypatch, refuse):
        async with model_for(leased, "openai_compatible", BASE_URL) as model:
            with pytest.raises(openai.BadRequestError) as failed:
                await model.ainvoke("hi")
    assert not isinstance(failed.value, ContextOverflowError)


@every_path
@pytest.mark.parametrize("name", ["gpt-6-astra", "gpt-5.6-sol"])
@pytest.mark.parametrize(
    ("provider", "base_url", "path"),
    [
        ("openai_compatible", BASE_URL, "/v1/chat/completions"),
        ("openai", BASE_URL, "/v1/chat/completions"),
        ("openai", None, "/v1/responses"),
    ],
)
async def test_a_gateway_is_asked_where_it_is_known_to_answer(
    provider: str,
    base_url: str | None,
    path: str,
    name: str,
    leased: bool | str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path)
        return httpx2.Response(400, json={"error": {"message": "stop here"}})

    with one_wire_for_both_paths(monkeypatch, refuse):
        async with model_for(leased, provider, base_url, name) as model:
            with pytest.raises(openai.BadRequestError):
                await model.bind_tools([look_up]).ainvoke("hi")
    assert asked == [path]


@pytest.mark.parametrize(
    ("code", "kind"), [("invalid_api_key", "auth"), ("rate_limit_exceeded", "rate_limit")]
)
def test_a_connection_test_reads_the_code_the_message_leaves_out(code: str, kind: str) -> None:
    response = httpx2.Response(400, request=httpx2.Request("POST", BASE_URL))
    refused = openai.BadRequestError(
        "Error code: 400 - Request refused",
        response=response,
        body={"message": "Request refused", "code": code},
    )
    result = _classify(refused)
    assert (result.kind, result.message) == (kind, "Request refused")
    assert result.raw is not None and code in result.raw
