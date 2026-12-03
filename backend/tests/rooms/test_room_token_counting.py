"""Room context editing must never submit messages to a provider's token counter."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from langchain.agents.middleware import ContextEditingMiddleware, ModelRequest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AnyMessage, HumanMessage
from langchain_core.messages.utils import count_tokens_approximately

from app.agent_runtime.room_call_guard import RoomCallGuard


def test_room_context_editing_counts_locally_and_preserves_shared_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_count = Mock(return_value=124)
    monkeypatch.setattr(ChatAnthropic, "get_num_tokens_from_messages", provider_count)
    provider_ids = Mock(return_value=[9, 12])
    monkeypatch.setattr(ChatAnthropic, "get_token_ids", provider_ids)
    model = ChatAnthropic.model_construct(model="fixture")
    room_model = RoomCallGuard(Mock(), Mock()).model(model, uuid4())

    messages: list[AnyMessage] = [HumanMessage(content="합성 데이터로 작성한 업무 요청입니다.")]
    request = ModelRequest(model=room_model, messages=messages)
    editor = ContextEditingMiddleware(token_count_method="model")
    counter = editor._resolve_token_counter(request)  # noqa: SLF001 - installed middleware path
    assert counter(messages) == count_tokens_approximately(messages)
    assert room_model.get_num_tokens("request!") == 2
    with pytest.raises(PermissionError, match="room_provider_tokenization_unavailable"):
        room_model.get_token_ids("request!")
    provider_count.assert_not_called()
    provider_ids.assert_not_called()
    assert model.get_num_tokens_from_messages(list(messages)) == 124
    assert model.get_token_ids("private") == [9, 12]
