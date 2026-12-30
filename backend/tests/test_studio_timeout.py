import json
from contextlib import aclosing, asynccontextmanager
from unittest.mock import Mock
from uuid import uuid4

import httpx2
import openai
import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from app.agent_runtime.runtime.reliability import _build_default_reliability_middleware


@tool
def compose_studio_draft(code: str):
    """Keep a draft."""
    return code


def make_request(model, *, current=True):
    messages = [
        HumanMessage(content="발표 자료를 작성해 줘"),
        AIMessage(
            content="",
            tool_calls=[{"id": "read", "name": "read_studio_reference", "args": {}}],
        ),
        ToolMessage(content="public guide", name="read_studio_reference", tool_call_id="read"),
    ]
    if not current:
        messages.append(HumanMessage(content="다른 질문"))
    return ModelRequest(
        model=model,
        tools=[compose_studio_draft],
        messages=messages,
        system_message=SystemMessage(content="Use the configured skills"),
        state={"messages": messages},
        runtime=Mock(),
    )


@asynccontextmanager
async def studio_model(monkeypatch, answer):
    from app.llm_gateway.attempts import Limits
    from app.llm_gateway.contracts import CallSpec, NullLedger, Route
    from app.llm_gateway.guard import GatewayGuard
    from app.llm_gateway.transports import direct
    from tests.authz.lease_provider_wire import install_wire
    from tests.llm_gateway.fakes import no_wait

    wire = install_wire(monkeypatch)
    wire.handler = lambda request, _lib: answer(request)
    route = Route("openai_compatible", "test", "synthetic", base_url="https://gateway.invalid/v1")
    guard = GatewayGuard.of(
        CallSpec("chat", uuid4()), route, NullLedger(), limits=Limits(), sleep=no_wait
    )
    async with aclosing(direct.chat_model(guard)) as owned:
        assert isinstance(owned.model, ChatOpenAI)
        yield owned.model


async def invoke(request):
    policy = _build_default_reliability_middleware([request.model], configured_types=set())[1]

    async def send(attempt):
        return await attempt.model.ainvoke([attempt.system_message, *attempt.messages])

    return await policy.awrap_model_call(request, send)


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [True, False])
async def test_a_retry_retains_the_authored_scope_and_reference_results(monkeypatch, current):
    from tests.llm_gateway.fakes import ANSWERS

    calls = []

    def answer(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx2.Response(504, json={"error": {"message": "temporary"}})
        return httpx2.Response(200, json=ANSWERS["openai"]("done"))

    async with studio_model(monkeypatch, answer) as model:
        request = make_request(model, current=current)
        model.extra_body = {"thinking": {"type": "adaptive"}, "output_config": {"effort": "high"}}
        result = await invoke(request)
        assert result.content == "done"
        assert model.root_async_client.max_retries == 0
        first, second = calls
        assert first.content == second.content
        assert requests_match(calls)
        sent = json.loads(second.content)["messages"]
        assert sent[0]["content"] == "Use the configured skills"
        assert [item["content"] for item in sent if item["role"] == "tool"] == ["public guide"]
        if not current:
            assert sent[-1]["content"] == "다른 질문"


def requests_match(requests):
    return all(
        json.loads(r.content).get("output_config", {}).get("effort") == "high" for r in requests
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", [True, False])
async def test_no_additional_retry_after_a_partial_stream(monkeypatch, transport):
    from app.agent_runtime.stream_retry_policy import PartialModelStreamError
    from tests.llm_gateway.fakes import frame

    calls = []

    class Partial(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield f"data: {json.dumps(frame('partial'))}\n\n".encode()
            if transport:
                raise httpx2.ReadError("transport")
            body = {"type": "openai_error", "message": "bad response status code 504"}
            yield f"data: {json.dumps({'error': body})}\n\n".encode()

    def answer(request):
        calls.append(request)
        return httpx2.Response(200, stream=Partial(), headers={"content-type": "text/event-stream"})

    async with studio_model(monkeypatch, answer) as model:
        request = make_request(model)
        seen = []

        async def consume():
            assert request.system_message is not None
            async for chunk in model.astream([request.system_message, *request.messages]):
                if chunk.content:
                    seen.append(chunk.content)

        with pytest.raises(PartialModelStreamError):
            await consume()
        assert seen == ["partial"]
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected"), [(504, 2), (503, 3), (401, 1), (403, 1), ("cancelled", 1)]
)
async def test_authoring_does_not_repeat_authentication_denials_or_exceed_the_send_budget(
    monkeypatch, failure, expected
):
    import asyncio

    calls = []
    started = asyncio.Event()

    async def answer(req):
        calls.append(req)
        if failure == "cancelled":
            started.set()
            await asyncio.Event().wait()
        assert isinstance(failure, int)
        return httpx2.Response(failure, json={"error": {"message": "test"}})

    async with studio_model(monkeypatch, answer) as model:
        request = make_request(model)
        error = asyncio.CancelledError if failure == "cancelled" else openai.APIStatusError
        task = asyncio.create_task(invoke(request))
        if failure == "cancelled":
            await asyncio.wait_for(started.wait(), 30)
            task.cancel()
        with pytest.raises(error):
            await task
        assert len(calls) == expected
        assert model.root_async_client.max_retries == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [True, False])
async def test_transport_does_not_repeat_a_request_marked_as_refused(monkeypatch, refused):
    from app.agent_runtime.runtime.model_refusal import resending_refused_request

    calls = []

    def unavailable(request):
        calls.append(request)
        raise httpx2.ConnectError("offline", request=request)

    async with studio_model(monkeypatch, unavailable) as model:
        token = resending_refused_request.set(refused)
        try:
            with pytest.raises(openai.APIConnectionError):
                await invoke(make_request(model))
        finally:
            resending_refused_request.reset(token)
    assert len(calls) == (1 if refused else 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("repeated", [1, 2, 0])
async def test_retrying_the_same_question_after_reference_calls_retains_the_budget(
    monkeypatch, repeated
):
    seen = []

    def busy(req):
        seen.append(req)
        return httpx2.Response(503, json={"error": {"message": "temporary"}})

    async with studio_model(monkeypatch, busy) as model:
        start = make_request(model)
        question = HumanMessage(content=start.messages[0].content if repeated else "요약만 해 줘")
        request = start.override(messages=[*start.messages, *([question] * max(1, repeated))])
        with pytest.raises(openai.InternalServerError):
            await invoke(request)
        assert model.root_async_client.max_retries == 0
        assert len(seen) == 3
        assert all(item.content == seen[0].content for item in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "expected"), [(500, 1), (504, 2)])
async def test_research_checks_the_first_gateway_response_before_resending(
    monkeypatch, status, expected
):
    sends = []

    def gateway(req):
        sends.append(req)
        detail = (
            "Custom code guardrail execution failed: 보안 정책 위반: 인증 정보"
            if status == 500
            else "temporary"
        )
        return httpx2.Response(status, json={"error": {"code": str(status), "message": detail}})

    async with studio_model(monkeypatch, gateway) as model:
        messages = [
            HumanMessage("원문을 찾아 줘"),
            AIMessage("", tool_calls=[{"name": "research_search", "args": {}, "id": "web"}]),
            ToolMessage("원문", name="research_search", tool_call_id="web"),
        ]
        request = make_request(model).override(messages=messages, tools=[])
        with pytest.raises(openai.APIStatusError):
            await invoke(request)
        assert len(sends) == expected
        assert model.root_async_client.max_retries == 0
