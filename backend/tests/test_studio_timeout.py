from unittest.mock import Mock

import httpx
import openai
import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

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


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [True, False])
async def test_only_the_active_authoring_turn_uses_one_send_per_application_attempt(current):
    import asyncio

    calls = []

    async def answer(req):
        calls.append(req)
        if len(calls) <= 2:
            return httpx.Response(504, json={"error": {"message": "temporary"}})
        return httpx.Response(
            200,
            json={
                "id": "completion",
                "object": "chat.completion",
                "model": "test",
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "done"},
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        model = ChatOpenAI(
            model="test",
            base_url="https://gateway.invalid/v1",
            api_key=SecretStr("synthetic"),
            metadata={"moldy_model_provider": "openai_compatible"},
            http_async_client=http,
            max_retries=2,
            extra_body={"thinking": {"type": "adaptive"}, "output_config": {"effort": "high"}},
        )
        request = make_request(model, current=current)
        retry = _build_default_reliability_middleware([model], configured_types=set())[1]
        retry.initial_delay = 0
        attempts = []

        async def handler(attempt):
            attempts.append(attempt)
            assert attempt.model.root_async_client.base_url == model.root_async_client.base_url
            assert attempt.model.extra_body == model.extra_body
            return await attempt.model.ainvoke([attempt.system_message, *attempt.messages])

        with pytest.MonkeyPatch.context() as patch:

            async def no_wait(_):
                return None

            patch.setattr(asyncio, "sleep", no_wait)
            result = await retry.awrap_model_call(request, handler)
        assert result.content == "done"
        assert len(calls) == 3
        assert model.root_async_client.max_retries == 2
        assert len(attempts) == (3 if current else 1)
        if current:
            assert "직전 요청" in str(attempts[1].system_message.content)
            assert "요청한 분량" in str(attempts[1].system_message.content)
            assert request.system_message
            assert "직전 요청" not in str(request.system_message.content)
            assert "지연이 반복" in str(attempts[-1].system_message.content)
            assert attempts[-1].messages == request.messages
            assert requests_match(calls)


def requests_match(requests):
    import json

    return all(
        json.loads(r.content).get("output_config", {}).get("effort") == "high" for r in requests
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", [True, False])
async def test_no_additional_retry_after_a_partial_stream(transport):
    from app.agent_runtime.stream_retry_policy import PartialModelStreamError

    model = ChatOpenAI(
        model="test",
        api_key=SecretStr("synthetic"),
        base_url="https://gateway.invalid/v1",
        metadata={"moldy_model_provider": "openai_compatible"},
    )
    request = make_request(model)
    retry = _build_default_reliability_middleware([model], configured_types=set())[1]
    retry.initial_delay = 0
    calls = []

    async def partial(attempt):
        calls.append(attempt)
        for callback in attempt.model.callbacks or []:
            callback.on_llm_new_token("partial")
        if transport:
            raise httpx.ReadError("transport")
        raise openai.InternalServerError(
            "gateway",
            response=httpx.Response(
                504, request=httpx.Request("POST", "https://gateway.invalid/v1/chat/completions")
            ),
            body=None,
        )

    with pytest.raises(PartialModelStreamError):
        await retry.awrap_model_call(request, partial)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "expected"), [(504, 3), (401, 1), (403, 1), ("cancelled", 1)])
async def test_authoring_does_not_repeat_authentication_denials_or_exceed_the_send_budget(
    failure, expected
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
        return httpx.Response(failure, json={"error": {"message": "test"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        model = ChatOpenAI(
            model="test",
            api_key=SecretStr("synthetic"),
            base_url="https://gateway.invalid/v1",
            metadata={"moldy_model_provider": "openai_compatible"},
            max_retries=2,
            http_async_client=http,
        )
        request = make_request(model)
        retry = _build_default_reliability_middleware([model], configured_types=set())[1]
        retry.initial_delay = 0

        async def send(attempt):
            return await attempt.model.ainvoke([attempt.system_message, *attempt.messages])

        error = asyncio.CancelledError if failure == "cancelled" else openai.APIStatusError
        task = asyncio.create_task(retry.awrap_model_call(request, send))
        if failure == "cancelled":
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
        with pytest.raises(error):
            await task
        assert len(calls) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [True, False])
async def test_transport_does_not_repeat_a_request_marked_as_refused(refused):
    from app.agent_runtime.runtime.model_refusal import resending_refused_request

    model = ChatOpenAI(
        model="test",
        api_key=SecretStr("synthetic"),
        base_url="https://gateway.invalid/v1",
        metadata={"moldy_model_provider": "openai_compatible"},
    )
    retry = _build_default_reliability_middleware([model], configured_types=set())[1]
    retry.initial_delay = 0
    calls = []

    async def unavailable(request):
        calls.append(request)
        raise openai.APIConnectionError(
            request=httpx.Request("POST", "https://gateway.invalid/v1/chat/completions")
        )

    token = resending_refused_request.set(refused)
    try:
        with pytest.raises(openai.APIConnectionError):
            await retry.awrap_model_call(make_request(model), unavailable)
    finally:
        resending_refused_request.reset(token)
    assert len(calls) == (1 if refused else 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("repeated", [1, 2, 0])
async def test_retrying_the_same_question_after_reference_calls_retains_the_budget(repeated):
    model = ChatOpenAI(
        model="test",
        api_key=SecretStr("synthetic"),
        base_url="https://gateway.invalid/v1",
        metadata={"moldy_model_provider": "openai_compatible"},
    )
    start = make_request(model)
    question = HumanMessage(content=start.messages[0].content if repeated else "요약만 해 줘")
    request = start.override(messages=[*start.messages, *([question] * max(1, repeated))])
    seen = []

    async def first(req):
        seen.append(req.model.root_async_client.max_retries)
        return AIMessage(content="done")

    policy = _build_default_reliability_middleware([model], configured_types=set())[1]
    await policy.awrap_model_call(request, first)
    assert seen == [0 if repeated else model.root_async_client.max_retries]


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "expected"), [(500, 1), (504, 3)])
async def test_research_checks_the_first_gateway_response_before_resending(status, expected):
    sends = []

    async def gateway(req):
        sends.append(req)
        detail = (
            "Custom code guardrail execution failed: 보안 정책 위반: 인증 정보"
            if status == 500
            else "temporary"
        )
        return httpx.Response(status, json={"error": {"code": str(status), "message": detail}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as http:
        model = ChatOpenAI(
            model="test",
            api_key=SecretStr("synthetic"),
            base_url="https://gateway.invalid/v1",
            metadata={"moldy_model_provider": "openai_compatible"},
            max_retries=2,
            http_async_client=http,
        )
        messages = [
            HumanMessage("원문을 찾아 줘"),
            AIMessage("", tool_calls=[{"name": "research_search", "args": {}, "id": "web"}]),
            ToolMessage("원문", name="research_search", tool_call_id="web"),
        ]
        request = make_request(model).override(messages=messages, tools=[])
        retry = _build_default_reliability_middleware([model], configured_types=set())[1]
        retry.initial_delay = 0

        async def send(attempt):
            assert attempt.system_message == request.system_message
            return await attempt.model.ainvoke([attempt.system_message, *attempt.messages])

        with pytest.raises(openai.APIStatusError):
            await retry.awrap_model_call(request, send)
        assert len(sends) == expected
        assert model.root_async_client.max_retries == 2
