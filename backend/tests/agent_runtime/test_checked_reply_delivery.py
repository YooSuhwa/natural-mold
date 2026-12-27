"""A reply the old PII middleware checks arrives in one piece and still reaches the chat."""

from __future__ import annotations

import itertools
from typing import Any, cast

from langchain.agents.middleware import PIIMiddleware
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.event_broker import EventBroker
from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.agent_runtime.runtime_component_builder import build_agent
from tests.agent_runtime.test_langgraph_streaming_compaction import _FakeModel


async def test_a_checked_reply_reaches_the_chat_once_without_the_address() -> None:
    model = _FakeModel(messages=itertools.cycle([AIMessage("write to a@b.com today")]))
    agent = build_agent(
        model,
        [],
        "sys",
        checkpointer=InMemorySaver(),
        middleware=[PIIMiddleware("email", apply_to_output=True)],
    )
    events: list[StoredProtocolEvent] = []

    async def persist(batch: list[dict[str, Any]]) -> None:
        events.extend(cast(list[StoredProtocolEvent], batch))

    wire = [
        frame
        async for frame in stream_agent_response_langgraph(
            agent,
            [HumanMessage("hello")],
            {"configurable": {"thread_id": "thread"}},
            run_id="run",
            broker=EventBroker("run"),
            persist_callback=persist,
        )
    ]

    projector = AgUiV1Projector(thread_id="thread", run_id="run")
    shown = [
        item.model_dump(mode="json", by_alias=True)
        for event in events
        for item in projector.project(event)
    ]
    text = "".join(item["delta"] for item in shown if item["type"] == "TEXT_MESSAGE_CONTENT")
    assert text == "write to [REDACTED_EMAIL] today"
    assert "a@b.com" not in "".join(wire)
