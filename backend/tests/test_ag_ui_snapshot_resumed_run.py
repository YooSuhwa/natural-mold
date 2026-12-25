"""A chat that waits for a workflow is resumed while its snapshot is being read."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from langgraph.graph.state import CompiledStateGraph

from app.exceptions import ConflictError
from app.models.conversation_run import ConversationRun
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.services import ag_ui_snapshot, conversation_run_service
from app.services.ag_ui_snapshot_runs import SnapshotRuns
from app.tenancy.checkpoint_audit import run_configurable
from tests.conftest import TestSession
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask
from tests.test_ag_ui_pending_checkpoint import chat as chat

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def waiting(chat: PausedChat) -> str:
    graph = chat.graph(tool=ask({"type": "workflow_wait", "workflow_run_id": str(uuid4())}))
    paused = await graph.ainvoke({"answers": []}, chat.config())
    (slot,) = paused["__interrupt__"]
    await chat.set_reported_interrupt(slot.id)
    return slot.id


async def _load(chat: PausedChat) -> AgUiSnapshot:
    return await ag_ui_snapshot.load_ag_ui_snapshot(chat.db, chat.conversation, chat.context)


async def _head(chat: PausedChat, graph: CompiledStateGraph) -> str:
    state = await graph.aget_state(chat.config())
    return state.config.get("configurable", {})["checkpoint_id"]


async def _resume(chat: PausedChat, interrupt_id: str) -> UUID:
    assert chat.run.agent_id is not None
    async with TestSession() as worker:
        run = await conversation_run_service.create_run(
            worker,
            conversation_id=chat.conversation.id,
            agent_id=chat.run.agent_id,
            context=chat.context,
            source="resume",
            parent_run_id=chat.run.id,
            interrupt_id=interrupt_id,
            input_preview=None,
        )
        await worker.commit()
        return run.id


async def test_a_run_resumed_after_the_runs_were_read_asks_for_another_read(
    chat: PausedChat, waiting: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert [slot.id for slot in (await _load(chat)).interrupts] == [waiting]
    read_runs = ag_ui_snapshot.snapshot_runs

    async def read_runs_then_resume(*args: Any, **kwargs: Any) -> SnapshotRuns:
        runs = await read_runs(*args, **kwargs)
        await _resume(chat, waiting)
        return runs

    with monkeypatch.context() as reading:
        reading.setattr(ag_ui_snapshot, "snapshot_runs", read_runs_then_resume)
        with pytest.raises(ConflictError) as refused:
            await _load(chat)
    assert refused.value.code == "AG_UI_SNAPSHOT_REQUIRED"

    view = await _load(chat)
    assert view.run_status == "queued" and view.active_run_id == view.run_id


async def test_a_run_resumed_on_another_branch_does_not_block_reading_this_one(
    chat: PausedChat, waiting: str
) -> None:
    resumed = await chat.db.get_one(ConversationRun, await _resume(chat, waiting))
    resumed.metadata_json = {**(resumed.metadata_json or {}), "checkpoint_id": "another-branch"}
    await chat.db.commit()

    view = await _load(chat)

    assert view.latest_physical_run_id == str(chat.run.id) and view.run_status == "interrupted"
    assert view.active_run_id is None and view.interrupts == []


async def test_a_resumed_run_is_active_in_a_chat_with_another_branch(chat: PausedChat) -> None:
    graph = chat.graph(tool=ask({"type": "workflow_wait", "workflow_run_id": str(uuid4())}))
    thread, tenant = str(chat.conversation.id), chat.context.tenant_id
    other = run_configurable(thread, uuid4(), tenant)
    await graph.aupdate_state({"configurable": other}, {"answers": ["base"]}, as_node="tool")
    fork = {"checkpoint_ns": "", "checkpoint_id": await _head(chat, graph)}
    await graph.aupdate_state(
        {"configurable": {**other, **fork}}, {"answers": ["other branch"]}, as_node="tool"
    )
    edited = {**run_configurable(thread, chat.run.id, tenant), **fork}
    paused = await graph.ainvoke({"answers": []}, {"configurable": edited})
    (slot,) = paused["__interrupt__"]
    await chat.set_reported_interrupt(slot.id)
    await chat.set_selection(await _head(chat, graph))
    assert [item.id for item in (await _load(chat)).interrupts] == [slot.id]

    resumed = await _resume(chat, slot.id)

    view = await _load(chat)
    assert view.run_status == "queued" and view.physical_run_id == str(resumed)
