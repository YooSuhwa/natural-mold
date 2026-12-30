from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai.middleware import OpenAIModerationMiddleware
from langgraph.runtime import Runtime
from openai import AsyncOpenAI, InternalServerError, OpenAI

from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryRoute
from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.room_moderation import room_moderation_clients
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, NullLedger, Route
from app.llm_gateway.credentials import guard_for_call
from app.llm_gateway.moderation import Moderation


@pytest.fixture
def meter(monkeypatch: pytest.MonkeyPatch) -> Moderation:
    model = "omni-moderation-latest"
    monkeypatch.setattr(
        "app.llm_gateway.moderation.metered_guard",
        lambda spec, route: guard_for_call(spec, route, ledger=NullLedger(), limits=Limits(1, 1)),
    )
    return Moderation(CallSpec("moderation", uuid4()), Route("openai", model, ""))


@pytest.fixture
async def moderation_wire() -> AsyncIterator[tuple[OpenAI, AsyncOpenAI, list[httpx2.Request]]]:
    requests: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if b"unavailable" in request.content:
            return httpx2.Response(503)
        return httpx2.Response(200, json={"results": [{"flagged": False}]})

    transport = httpx2.MockTransport(answer)
    with httpx2.Client(transport=transport) as http:
        sync_client = OpenAI(
            api_key="room-test", base_url="https://agent.test/v1", http_client=http
        )
        async_client = AsyncOpenAI(
            api_key="room-test",
            base_url="https://agent.test/v1",
            http_client=httpx2.AsyncClient(transport=transport),
            max_retries=2,
        )
        async with async_client:
            yield sync_client, async_client, requests


async def test_input_then_output_rechecks_before_sending_and_sync_is_denied(
    moderation_wire: tuple[OpenAI, AsyncOpenAI, list[httpx2.Request]],
    meter: Moderation,
) -> None:
    sync_client, async_client, requests = moderation_wire
    guard = AsyncMock(spec=RoomCallGuard)
    guard.verify.side_effect = [None, PermissionError("removed")]
    model_id = uuid4()
    model_name = "omni-moderation-latest"
    route = RoomAuxiliaryRoute("openai", model_name, "https://agent.test/v1")
    client, async_room_client = room_moderation_clients(
        sync_client,
        async_client,
        guard,
        model_id=model_id,
        meter=meter,
        route=route,
        model_name=model_name,
    )
    options: dict[str, Any] = {"client": client, "async_client": async_room_client}
    middleware = OpenAIModerationMiddleware(**options)
    assert await middleware.abefore_model({"messages": [HumanMessage("hi")]}, Runtime()) is None
    with pytest.raises(PermissionError, match="removed"):
        await middleware.aafter_model({"messages": [AIMessage("ready")]}, Runtime())
    with pytest.raises(PermissionError, match="room_model_requires_async_admission"):
        middleware.before_model({"messages": [HumanMessage("sync")]}, Runtime())
    with pytest.raises(PermissionError, match="room_moderation_model_changed"):
        await async_room_client.moderations.create(input="hi", model="another-model")
    assert guard.verify.await_count == 2
    assert all(
        call.kwargs
        == {"before_model": True, "model_id": model_id, "auxiliary_model": route, "unmetered": True}
        for call in guard.verify.await_args_list
    )
    assert len(requests) == 1
    assert str(requests[0].url) == "https://agent.test/v1/moderations"
    assert requests[0].headers["authorization"] == "Bearer room-test"


async def test_no_provider_retry_under_one_room_admission(
    moderation_wire: tuple[OpenAI, AsyncOpenAI, list[httpx2.Request]],
    meter: Moderation,
) -> None:
    sync_client, async_client, requests = moderation_wire
    guard = AsyncMock(spec=RoomCallGuard)
    model_id = uuid4()
    _, room_client = room_moderation_clients(
        sync_client,
        async_client,
        guard,
        model_id=model_id,
        meter=meter,
        route=None,
        model_name="omni-moderation-latest",
    )
    with pytest.raises(InternalServerError):
        await room_client.moderations.create(input="unavailable", model="omni-moderation-latest")
    guard.verify.assert_awaited_once_with(before_model=True, model_id=model_id, unmetered=True)
    assert len(requests) == 1
    assert async_client.max_retries == 2
