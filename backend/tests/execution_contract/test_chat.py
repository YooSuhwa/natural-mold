from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.authz.conversation_run_scope import RunConversationTarget, RunExecutionTarget
from app.chat_recovery.fence import fence_for_run
from app.chat_recovery.receipts import (
    ToolDispatch,
    ToolRecoveryBlocked,
    confirm_dispatch,
    reserve_dispatch,
)
from app.config import settings
from app.models.execution_contract import (
    Continuation,
    Effect,
    ExecutionRequest,
    Participant,
    Reservation,
)
from app.services import conversation_run_queue_service as queue
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_transitions import _transition_to_running
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent

CTX = unit_context(TEST_USER_ID)


async def submit(db, cid, text="hello", *, key="id", files=(), checkpoint=None):
    return await queue.enqueue_input(
        db,
        conversation_id=cid,
        context=CTX,
        client_request_id=key,
        source="chat",
        input_payload={"messages": [{"role": "user", "content": text}]},
        attachment_ids=list(files),
        checkpoint_id=checkpoint,
        priority=0,
    )


async def test_g01_chat_duplicate(db):
    cid = await seed_conversation_with_agent()
    files = (uuid4(), uuid4())
    item = await submit(db, cid, files=files, checkpoint="before")
    assert item.execution_request_id
    await db.commit()
    assert (await submit(db, cid, files=files, checkpoint="before")).id == item.id
    for body, order, point in [
        ("changed", files, "before"),
        ("hello", files[::-1], "before"),
        ("hello", files, "after"),
    ]:
        with pytest.raises(HTTPException) as error:
            await submit(db, cid, body, files=order, checkpoint=point)
        assert error.value.status_code == 409
    assert (await db.scalars(select(ExecutionRequest.request_id))).all() == [
        item.execution_request_id
    ]
    assert item.input_payload == {"messages": [{"role": "user", "content": "hello"}]}


async def test_g02_edit_and_retry(db):
    cid = await seed_conversation_with_agent()
    item = await submit(db, cid)
    first = item.execution_request_id
    await db.commit()
    edited = await queue.edit_pending_input(
        db,
        conversation_id=cid,
        input_id=item.id,
        context=CTX,
        expected_revision=1,
        input_payload={"messages": [{"role": "user", "content": "edited"}]},
    )
    assert edited.execution_request_id != first
    assert (await db.get(ExecutionRequest, first)).state == "superseded"
    retried = await submit(db, cid, key="retry:client")
    assert retried.execution_request_id not in (first, edited.execution_request_id)


async def test_g10_real_queue_resume_and_receipt(db):
    cid = await seed_conversation_with_agent()
    item = await submit(db, cid)
    await db.commit()
    bound = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert bound
    run = bound.run
    assert run.agent_id
    await db.commit()
    target = RunExecutionTarget(run.id, RunConversationTarget(cid, run.agent_id, CTX))
    started, ok = await _transition_to_running(target, worker_instance_id="worker")
    assert started and ok
    fence = fence_for_run(started)
    tool = ToolDispatch("id", "lookup", "a" * 64, True)
    assert await reserve_dispatch(fence, tool) is None
    await confirm_dispatch(fence, tool, {"text": "result"})
    await db.refresh(run)
    await transition_run(db, run, "interrupted", interrupt_id="approval")
    await db.commit()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=cid,
            root_agent_id=run.agent_id,
            context=CTX,
            source="chat",
            run_source="resume",
            parent_run_id=run.id,
            input_preview=None,
            interrupt_id="approval",
        ),
    )
    await db.commit()
    resumed, ok = await _transition_to_running(
        RunExecutionTarget(accepted.run_id, target.conversation), worker_instance_id="worker2"
    )
    assert resumed and ok
    assert await reserve_dispatch(fence_for_run(resumed), tool) == {"text": "result"}
    resumed = await db.get(type(run), resumed.id, populate_existing=True)
    await transition_run(db, resumed, "completed")
    await db.commit()
    req = (await db.scalars(select(ExecutionRequest))).one()
    assert req.request_id == item.execution_request_id and req.root_run_id == run.id
    assert req.state == "succeeded"
    paths = (await db.scalars(select(Participant.path_id))).all()
    assert len(paths) == 2 and len(set(paths)) == 1
    assert await db.scalar(select(Continuation.resumed_run_id)) == resumed.id
    assert (await db.scalars(select(Effect.state))).all() == ["completed"]


@pytest.mark.parametrize("mode", ["off", "observe", "other_org"])
async def test_g11_native_untouched(db, monkeypatch, mode):
    if mode == "other_org":
        monkeypatch.setattr(settings, "execution_contract_trials", {CTX.tenant_id: [uuid4()]})
    else:
        monkeypatch.setattr(settings, "execution_contract_mode", mode)
    cid = await seed_conversation_with_agent()
    item = await submit(db, cid)
    await db.commit()
    assert not item.execution_request_id
    assert await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert not (await db.scalars(select(ExecutionRequest))).all()
    assert not (await db.scalars(select(Reservation))).all()


async def test_g11_pause_resume(db, monkeypatch):
    cid = await seed_conversation_with_agent()
    item = await submit(db, cid)
    await db.commit()
    monkeypatch.setattr(settings, "execution_contract_worker_version", 0)
    assert not await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    monkeypatch.setattr(settings, "execution_contract_worker_version", 1)
    bound = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert bound
    await db.commit()
    assert bound.run.agent_id
    started, _ = await _transition_to_running(
        RunExecutionTarget(bound.run.id, RunConversationTarget(cid, bound.run.agent_id, CTX)),
        worker_instance_id="w",
    )
    assert started
    monkeypatch.setattr(settings, "execution_contract_stopped", True)
    with pytest.raises(ToolRecoveryBlocked):
        await reserve_dispatch(fence_for_run(started), ToolDispatch("id", "send", "a" * 64, False))
    assert not (await db.scalars(select(Effect))).all()
    assert await db.get(ExecutionRequest, item.execution_request_id)
    with pytest.raises(HTTPException):
        await submit(db, cid, key="second")


async def test_v1_ask_user_resume(db):
    from langchain_core.messages import AIMessage, ToolCall
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    from app.agent_runtime.runtime_component_builder import build_agent
    from app.agent_runtime.tools.ask_user import ask_user
    from app.chat_recovery.fence import run_fence_scope
    from tests.authz.runtime_prototype import ScriptedModel

    cid = await seed_conversation_with_agent()
    await submit(db, cid)
    await db.commit()
    claimed = await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    assert claimed
    run = claimed.run
    assert run.agent_id
    await db.commit()
    target = RunExecutionTarget(run.id, RunConversationTarget(cid, run.agent_id, CTX))
    started, ok = await _transition_to_running(target, worker_instance_id="worker")
    assert started and ok
    cfg = {"configurable": {"thread_id": str(cid)}}
    with run_fence_scope(fence_for_run(started)):
        call = ToolCall(name="ask_user", args={"question": "Pick one"}, id="pick", type="tool_call")
        model = ScriptedModel(
            responses=[AIMessage(id="one", content="", tool_calls=[call]), AIMessage("done")]
        )
        graph = build_agent(model, [ask_user], "Test", checkpointer=InMemorySaver())
        result = await graph.ainvoke({"messages": [("user", "Choose")]}, config=cfg)
    await db.refresh(run)
    iid = result["__interrupt__"][0].id
    await transition_run(db, run, "interrupted", interrupt_id=iid)
    await db.commit()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=cid,
            root_agent_id=run.agent_id,
            context=CTX,
            source="chat",
            run_source="resume",
            parent_run_id=run.id,
            input_preview=None,
            interrupt_id=iid,
        ),
    )
    await db.commit()
    resumed, ok = await _transition_to_running(
        RunExecutionTarget(accepted.run_id, target.conversation), worker_instance_id="worker2"
    )
    assert resumed and ok
    with run_fence_scope(fence_for_run(resumed)):
        result = await graph.ainvoke(Command(resume="Hello"), config=cfg)
        assert result["messages"][-1].content == "done"
    assert "unknown" not in await db.scalars(select(Effect.state))


async def test_observe_compares_without_writes(db, monkeypatch, caplog):
    monkeypatch.setattr(settings, "execution_contract_mode", "observe")
    caplog.set_level("INFO", logger="app.services.execution_contract.chat")
    cid = await seed_conversation_with_agent()
    await submit(db, cid)
    assert "native=accepted candidate=accepted" in caplog.text
    monkeypatch.setattr("app.services.execution_contract.chat.live_proof", lambda db: None)
    await submit(db, cid, key="second")
    assert "native=accepted candidate=denied" in caplog.text
    assert not (await db.scalars(select(ExecutionRequest))).all()
