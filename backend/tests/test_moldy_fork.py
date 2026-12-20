from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from deepagents.graph import DeepAgentState
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Overwrite
from sqlalchemy import select

from app.agent_runtime.moldy_platform import ReadRequest
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_deferred_delivery import _prepare
from app.services.ag_ui_fork_branch import adopt_fork_branch
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.moldy_platform import read
from app.tenancy.checkpoint_audit import run_configurable
from tests.test_ag_ui_command_http import _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_ag_ui_fork_branch import ForkGraphInput, ask_fork
from tests.test_moldy_selections import selection as selection


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("operation", ["edit", "regenerate"])
@pytest.mark.parametrize("revoked", [True, False])
async def test_branch_keeps_authorized_homonym(
    db, client, selection, detached_reader, monkeypatch, operation, revoked
):
    main, body, targets, _ = selection
    cid = main.execution_conversation_id
    endpoint = _endpoint(cid)
    ctx = OrgContext(main.org_id, main.tenant_id, main.user_id)
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    deferred = AsyncMock()
    monkeypatch.setattr("app.services.ag_ui_deferred_delivery.dispatch_ag_ui_run", deferred)
    assert (await client.post(endpoint, json=body)).status_code == 200
    busy = (await db.scalars(select(ConversationRun).filter_by(conversation_id=cid))).one()
    await transition_run(db, busy, "completed")
    await db.commit()
    claimed = await claim_next_input(db, conversation_id=cid, context=ctx)
    assert claimed
    run = claimed.run
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-original")
    await db.commit()
    assert run.metadata_json and run.metadata_json["moldy_selection_input"] == str(claimed.input.id)
    builder = StateGraph(DeepAgentState, input_schema=ForkGraphInput)
    builder.add_node("answer", ask_fork)
    builder.add_edge(START, "answer")
    builder.add_edge("answer", END)
    graph = builder.compile(checkpointer=saver)
    config: RunnableConfig = {"configurable": run_configurable(str(cid), run.id, ctx.tenant_id)}
    await graph.ainvoke(
        {"messages": [HumanMessage(content=body["messages"][0]["content"])]}, config
    )
    checkpoints = [x.checkpoint["id"] async for x in saver.alist(config)]
    await transition_run(db, run, "completed")
    await db.commit()
    fork = {
        **body,
        "runId": str(uuid4()),
        "messages": (
            []
            if operation == "regenerate"
            else [{"role": "user", "content": "@리서처에게 다시 물어보세요", "id": "u-fork"}]
        ),
        "forwardedProps": {
            "moldy": {
                "main": body["forwardedProps"]["moldy"]["main"],
                "operation": operation,
                "expectedHead": checkpoints[0],
                "checkpointId": checkpoints[1 if operation == "regenerate" else -1],
            }
        },
    }
    if operation == "edit":
        erased = {
            **fork,
            "runId": str(uuid4()),
            "messages": [{"role": "user", "id": "u-erased", "content": "다른 담당자"}],
        }
        assert (await client.post(endpoint, json=erased)).status_code == 409
        deferred.assert_not_awaited()
    reply = await client.post(endpoint, json=fork)
    assert reply.status_code == 200, reply.text
    deferred.assert_awaited_once()
    assert deferred.await_args
    physical = deferred.await_args.args[0]
    original = await db.get_one(Agent, UUID(targets[0]["id"]))
    if revoked:
        from datetime import UTC, datetime

        original.archived_at = datetime.now(UTC)
        await db.commit()
        with pytest.raises(AppError) as exc:
            await _prepare(db, physical)
        assert exc.value.status == 404
        await db.rollback()
        assert (await client.post(endpoint, json=fork)).status_code == 404
        deferred.assert_awaited_once()
        return
    pre = await _prepare(db, physical)
    assert pre and pre.run.metadata_json
    assert pre.run.metadata_json.get("moldy_selection_input") == str(claimed.input.id)
    from app.chat_recovery.fence import claim_run_owner, visible_main_messages

    await transition_run(db, pre.run, "running", worker_instance_id="moldy-eg-e-fork")
    fence = claim_run_owner(pre.run, "moldy-eg-e-fork")
    await db.commit()
    assert await visible_main_messages(fence) is None
    from app.services.moldy_platform import authorized_source

    assert authorized_source(pre.run)
    assert not authorized_source(
        ConversationRun(source=operation, metadata_json={"moldy_fork_input": str(claimed.input.id)})
    )
    selections = await read(db, pre.run, ReadRequest(kind="selected"))
    assert [item["id"] for item in selections["items"]] == [targets[0]["id"]]
    assert (await client.post(endpoint, json=fork)).status_code == 200
    native = pre.input_payload
    assert isinstance(native, dict) and isinstance(native.get("messages"), Overwrite)
    conf = run_configurable(str(cid), physical, ctx.tenant_id)
    await graph.ainvoke(
        {"messages": native["messages"]},
        {
            "configurable": {
                **conf,
                "checkpoint_id": fork["forwardedProps"]["moldy"]["checkpointId"],
            }
        },
    )
    conversation = await db.get_one(Conversation, cid)
    await adopt_fork_branch(db, conversation, ctx, pre.run)
    await transition_run(db, pre.run, "completed")
    await db.commit()
    await db.refresh(main)
    await db.refresh(conversation)
    assert (
        conversation.active_branch_checkpoint_id
        and main.checkpoint_id == conversation.active_branch_checkpoint_id
    )
    assert main.context_revision == 4
    assert (await client.post(endpoint, json=fork)).status_code == 200
    assert (await client.post(endpoint, json={**body, "runId": str(uuid4())})).status_code == 409
    original = await db.get_one(Agent, UUID(targets[0]["id"]))
    original.name = "다른 이름"
    await db.commit()
    assert (await client.post(endpoint, json=fork)).status_code == 409
    deferred.assert_awaited_once()
