"""A token limit can consume a full request without emitting any usable answer."""

from typing import Any

import pytest
from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.messages.tool import tool_call

from app.agent_runtime.run_error_codes import protected_stream_error, run_error_code
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.runtime.models import _is_retryable_model_error
from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware

CALL = tool_call(name="count", args={}, id="call-1")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("result", ["empty", "cut tool", "text", "tool"])
@pytest.mark.parametrize(
    "limit",
    [
        {"finish_reason": "length"},
        {"finish_reason": "MAX_TOKENS"},
        {"stop_reason": "max_tokens"},
        {"stop_reason": "model_context_window_exceeded"},
        {"incomplete_details": {"reason": "max_output_tokens"}},
    ],
    ids=["openai", "google", "claude", "claude context window", "openai responses"],
)
async def test_length_exhaustion_never_commits_an_unusable_answer(
    stream: bool, result: str, limit: dict[str, Any]
) -> None:
    calls = 0
    request = ModelRequest(model=FakeListChatModel(responses=["unused"]), messages=[])
    middleware = EmptyContentRetryMiddleware(max_retries=1)

    def provider(_: Any) -> ModelResponse:
        nonlocal calls
        calls += 1
        message = AIMessage(content="", response_metadata=limit)
        if result == "cut tool":
            message.tool_calls = [CALL]
        if calls == 2 and result == "text":
            message.content = "26"
        if calls == 2 and result == "tool":
            message = AIMessage(content="", tool_calls=[CALL])
        return ModelResponse(result=[message])

    async def send(_: Any) -> ModelResponse:
        return provider(request)

    async def run() -> ModelResponse:
        if stream:
            return await middleware.awrap_model_call(request, send)
        return middleware.wrap_model_call(request, provider)

    if result in ("empty", "cut tool"):
        with pytest.raises(OutputLimitError) as exc:
            await run()
        assert not _is_retryable_model_error(exc.value)
        assert run_error_code(exc.value, "stream_error") == "output_truncated"
        in_protected_chat = protected_stream_error(exc.value)
        assert run_error_code(in_protected_chat, "stream_error") == "output_truncated"
    else:
        response = await run()
        assert isinstance(response.result[0], AIMessage)
        assert (
            response.result[0].content == "26"
            if result == "text"
            else response.result[0].tool_calls
        )
    assert calls == 2


@pytest.mark.parametrize(
    "output", [None, ToolStrategy({"title": "Report", "type": "object"})], ids=["free", "format"]
)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "refused",
    [
        AIMessage("", response_metadata={"finish_reason": "content_filter"}),
        AIMessage(
            [{"type": "refusal", "refusal": "no"}], response_metadata={"stop_reason": "refusal"}
        ),
        AIMessage(
            "", additional_kwargs={"refusal": "no"}, response_metadata={"finish_reason": "stop"}
        ),
    ],
    ids=["filtered", "claude", "openai"],
)
async def test_a_refused_request_is_not_sent_again(
    stream: bool, refused: AIMessage, output: ToolStrategy[Any] | None
) -> None:
    calls = 0
    request = ModelRequest(
        model=FakeListChatModel(responses=["unused"]), messages=[], response_format=output
    )
    middleware = EmptyContentRetryMiddleware(max_retries=1)

    def provider(_: Any) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(result=[refused])

    async def send(_: Any) -> ModelResponse:
        return provider(_)

    if stream:
        response = await middleware.awrap_model_call(request, send)
    else:
        response = middleware.wrap_model_call(request, provider)
    assert calls == 1
    assert response.result == [refused]
