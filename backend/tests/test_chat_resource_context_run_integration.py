from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.agent_runtime import checkpointer
from app.services import conversation_run_queue_worker
from app.services.chat_resource_context_payload import (
    INTERNAL_RESOURCE_CONTEXT_KEY,
    frozen_resource_context_from_payload,
)
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import (
    context_command,
    input_for_command,
    seed_context_attachment,
)

pytestmark = pytest.mark.usefixtures("detached_reader")


@dataclass(frozen=True, slots=True)
class DispatchCapture:
    storage_root: Path
    payloads: list[dict[str, Any]]


@pytest.fixture
def dispatch_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> DispatchCapture:
    payloads: list[dict[str, Any]] = []

    async def capture_start(**kwargs: Any) -> None:
        payloads.append(kwargs["input_payload"])

    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", capture_start)
    return DispatchCapture(storage_root=tmp_path, payloads=payloads)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_run_start_persists_dispatches_and_replays_frozen_context(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    client: AsyncClient,
    db: AsyncSession,
    dispatch_capture: DispatchCapture,
) -> None:
    monkeypatch.setattr("app.config.settings.document_read_v2", enabled)
    conversation_id = await seed_conversation_with_agent()
    attachment = await seed_context_attachment(db, conversation_id, dispatch_capture.storage_root)
    await db.commit()
    endpoint = f"/api/conversations/{conversation_id}/ag-ui/runs"
    body = context_command(conversation_id, attachment.id, "context-idempotent")

    first = await client.post(endpoint, json=body)
    assert first.status_code == 200
    queued = await input_for_command(db, conversation_id, body["runId"])
    assert queued.run_id is not None
    frozen = frozen_resource_context_from_payload(queued.input_payload)
    assert frozen is not None
    assert frozen.resources[0].document and not frozen.resources[0].text
    assert frozen.resources[0].content_sha256 == hashlib.sha256(b"enqueue snapshot").hexdigest()
    assert len(dispatch_capture.payloads) == 1
    assert INTERNAL_RESOURCE_CONTEXT_KEY not in dispatch_capture.payloads[0]
    assert dispatch_capture.payloads[0]["messages"][0]["role"] == "user"

    await run_in_threadpool(
        Path(attachment.storage_path).write_text,
        "changed after acceptance",
        encoding="utf-8",
    )
    retried = await client.post(endpoint, json=body)
    assert retried.status_code == 200
    await db.refresh(queued)
    replayed = frozen_resource_context_from_payload(queued.input_payload)
    assert replayed is not None
    assert replayed.resources[0].document and not replayed.resources[0].text
    assert replayed.resources[0].content_sha256 == hashlib.sha256(b"enqueue snapshot").hexdigest()

    listed = await client.get(f"/api/conversations/{conversation_id}/run-inputs")
    item = listed.json()["items"][0]
    assert item["resource_context"] == [
        {"kind": "file", "id": str(attachment.id), "label": "shown label"}
    ]
    assert INTERNAL_RESOURCE_CONTEXT_KEY not in item["input_payload"]
    assert "enqueue snapshot" not in listed.text


@pytest.mark.asyncio
async def test_direct_run_start_injects_context_only_as_user_input(
    client: AsyncClient,
    db: AsyncSession,
    dispatch_capture: DispatchCapture,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    attachment = await seed_context_attachment(db, conversation_id, dispatch_capture.storage_root)
    await db.commit()
    endpoint = f"/api/conversations/{conversation_id}/ag-ui/runs"
    body = context_command(conversation_id, attachment.id, "direct-context")

    response = await client.post(endpoint, json=body)

    assert response.status_code == 200
    assert len(dispatch_capture.payloads) == 1
    runtime_payload = dispatch_capture.payloads[0]
    assert INTERNAL_RESOURCE_CONTEXT_KEY not in runtime_payload
    assert runtime_payload["messages"][0]["role"] == "user"
    assert runtime_payload["messages"][0]["content"] == "use context"
    persisted = await input_for_command(db, conversation_id, body["runId"])
    assert persisted.run_id is not None
    frozen = frozen_resource_context_from_payload(persisted.input_payload)
    assert frozen is not None
    assert frozen.resources[0].document and not frozen.resources[0].text
    assert frozen.resources[0].content_sha256 == hashlib.sha256(b"enqueue snapshot").hexdigest()


@pytest.mark.asyncio
async def test_context_edit_preserves_checkpoint_and_submitted_message(
    client: AsyncClient,
    db: AsyncSession,
    dispatch_capture: DispatchCapture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import HumanMessage
    from langchain_core.runnables import RunnableConfig
    from langgraph.checkpoint.base import get_checkpoint_id
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.types import Overwrite

    from app.agent_runtime.attachment_inputs import FORK_APPEND_COUNT

    saver = InMemorySaver()
    monkeypatch.setattr(checkpointer, "_checkpointer", saver)
    conversation_id = await seed_conversation_with_agent()
    attachment = await seed_context_attachment(db, conversation_id, dispatch_capture.storage_root)
    await db.commit()

    graph = (
        StateGraph(MessagesState)
        .add_node("keep", lambda state: {})
        .add_edge(START, "keep")
        .add_edge("keep", END)
        .compile(checkpointer=saver)
    )
    config: RunnableConfig = {"configurable": {"thread_id": str(conversation_id)}}
    await graph.ainvoke({"messages": [HumanMessage("prior turn")]}, config)
    target = get_checkpoint_id((await graph.aget_state(config)).config)
    await graph.ainvoke({"messages": [HumanMessage("original user turn")]}, config)
    head = get_checkpoint_id((await graph.aget_state(config)).config)
    assert target and head and target != head
    body = context_command(
        conversation_id,
        attachment.id,
        "context-fork",
        operation="edit",
        checkpointId=target,
        expectedHead=head,
    )

    response = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=body,
    )

    assert response.status_code == 200
    (payload,) = dispatch_capture.payloads
    assert isinstance(payload["messages"], Overwrite)
    prior, edited = payload["messages"].value
    assert prior.content == "prior turn"
    assert "enqueue snapshot" not in str(payload)
    assert payload["_moldy_runtime_documents"]["resources"][0]["document"]
    assert edited.content == "use context"
    assert payload[FORK_APPEND_COUNT] == 1
