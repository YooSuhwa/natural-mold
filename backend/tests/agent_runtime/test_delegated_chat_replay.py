"""Replay the same completed delegation from the 0.7.32 journal and the installed SDK.

The JSON Lines fixture holds the persist callback's output from _current_journal on
Deep Agents 0.7.32 / LangGraph 1.2.19. All messages and model responses are synthetic.
Each line is an entire persisted event, including upstream and synthesized tool events.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from deepagents import create_deep_agent
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.models.conversation_run import ConversationRun
from app.services import trace_storage
from tests.agent_runtime.test_moldy_v3_runtime_state import FakeToolBindingChatModel
from tests.test_ag_ui_v1_read_recovery import _sign_in
from tests.test_conversation_run_message_links import _seed_conversation

pytestmark = pytest.mark.filterwarnings(
    "ignore:The v3 streaming protocol on Pregel is experimental"
)
_THREAD_ID = uuid.UUID("10000000-0000-4000-8000-000000000032")
_RUN_ID = uuid.UUID("40000000-0000-4000-8000-000000000032")
_ARCHIVE = Path(__file__).with_name("fixtures") / "delegated_chat_0_7_32.jsonl"
_ROOT_IDS = ["boss-task", "boss-final"]


async def _current_journal() -> list[dict[str, Any]]:
    supervisor = FakeToolBindingChatModel(
        responses=[
            AIMessage(
                id="boss-task",
                content="위임합니다.",
                tool_calls=[
                    {
                        "id": "call-research",
                        "name": "task",
                        "args": {"description": "fixture only", "subagent_type": "researcher"},
                    }
                ],
            ),
            AIMessage(id="boss-final", content="조사를 마쳤습니다."),
        ]
    )
    child = FakeToolBindingChatModel(
        responses=[AIMessage(id="child-summary", content="대상은 세 곳입니다.")]
    )
    graph = create_deep_agent(
        model=supervisor,
        subagents=[
            {
                "name": "researcher",
                "description": "Collect fixture count.",
                "system_prompt": "Return fixture count.",
                "model": child,
            }
        ],
        checkpointer=InMemorySaver(),
    )
    records: list[dict[str, Any]] = []
    message_ids: list[str] = []

    async def capture(events: list[dict[str, Any]]) -> None:
        records.extend(events)

    async for _ in stream_agent_response_langgraph(
        graph,
        {"messages": [{"role": "user", "id": "user-request", "content": "세 곳을 확인해 줘."}]},
        {"configurable": {"thread_id": str(_THREAD_ID)}},
        run_id=str(_RUN_ID),
        persist_callback=capture,
        msg_id_sink=message_ids,
    ):
        pass
    assert message_ids == _ROOT_IDS
    return records


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["0.7.32", "installed"])
@pytest.mark.usefixtures("legacy_child_history")
async def test_delegated_chat_keeps_root_message_links_and_child_identity_on_replay(
    db: AsyncSession, client: AsyncClient, source: str
) -> None:
    if source == "installed":
        records = await _current_journal()
    else:
        records = [json.loads(line) for line in _ARCHIVE.read_text(encoding="utf-8").splitlines()]
    assert {r["run_id"] for r in records} == {str(_RUN_ID)}
    assert {r["thread_id"] for r in records} == {str(_THREAD_ID)}
    agent, conversation = await _seed_conversation(db, conversation_id=_THREAD_ID)
    db.add(
        ConversationRun(
            id=_RUN_ID,
            conversation_id=conversation.id,
            agent_id=agent.id,
            user_id=agent.user_id,
            tenant_id=agent.tenant_id,
            org_id=agent.org_id,
            source="chat",
            status="completed",
            is_active=False,
        )
    )
    await trace_storage.append_events(
        db, conversation_id=conversation.id, assistant_msg_id=str(_RUN_ID), events_chunk=records
    )
    await trace_storage.finalize_turn(
        db, assistant_msg_id=str(_RUN_ID), raw_msg_ids=_ROOT_IDS, conversation_id=conversation.id
    )
    await db.commit()

    links = await client.get(
        f"/api/conversations/{conversation.id}/run-message-links",
        params=[("message_id", mid) for mid in [*_ROOT_IDS, "child-summary", "call-research"]],
    )
    assert links.status_code == 200
    assert links.json() == [{"message_id": mid, "run_id": str(_RUN_ID)} for mid in _ROOT_IDS]
    wire = records
    (child_start,) = [
        e["data"]
        for e in wire
        if e["method"] == "lifecycle" and e["data"].get("graph_name") == "researcher"
    ]
    assert child_start["cause"] == {"type": "toolCall", "tool_call_id": "call-research"}
    child_namespace = child_start["namespace"]
    assert child_namespace and child_namespace[0].startswith("tools:")
    messages = [e for e in wire if e["method"] == "messages"]
    assert [(m["namespace"], m["data"]["id"], m["data"]["content"]) for m in messages] == [
        ([], "boss-task", "위임합니다."),
        (child_namespace, "child-summary", "대상은 세 곳입니다."),
        ([], "boss-final", "조사를 마쳤습니다."),
    ]
    assert wire[0]["data"] == {"event": "running"}
    assert wire[-1]["data"] == {"event": "completed"}
    tools = [e["data"] for e in wire if e["method"] == "tools"]
    assert {event["tool_call_id"] for event in tools} == {"call-research"}
    assert {event["event"] for event in tools} == {"tool-started", "tool-finished"}
    assert messages[0]["data"]["tool_calls"][0]["id"] == "call-research"

    await _sign_in(client)
    events_url = f"/api/conversations/{conversation.id}/ag-ui/events"
    params = {"runId": str(_RUN_ID)}
    restored = await client.get(events_url, params=params)
    assert restored.status_code == 200, restored.text
    frames = restored.json()["frames"]
    rendered = [frame["event"] for frame in frames]
    assert rendered[0]["type"] == "RUN_STARTED" and rendered[-1]["type"] == "RUN_FINISHED"
    texts = [frame for frame in rendered if frame["type"] == "TEXT_MESSAGE_CONTENT"]
    assert [frame["delta"] for frame in texts] == [
        "위임합니다.",
        "대상은 세 곳입니다.",
        "조사를 마쳤습니다.",
    ]
    assert not texts[0].get("subagentRunId") and not texts[2].get("subagentRunId")
    assert texts[1]["subagentRunId"]
    child_text = rendered.index(texts[1])
    reconnected = await client.get(events_url, params={**params, "after": frames[child_text]["id"]})
    assert reconnected.status_code == 200, reconnected.text
    assert reconnected.json()["frames"] == frames[child_text + 1 :]
    assert reconnected.json()["terminal"] is True
