from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime.moldy_budget import MainInputLimitExceeded, MainInputLimitMissing
from app.agent_runtime.moldy_platform import tool
from app.agent_runtime.run_recovery_checkpoint import bind_recoverable_state_input
from app.agent_runtime.runtime_agent_builder import build_agent
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.moldy_platform import read
from tests.conftest import override_get_current_user
from tests.test_ag_ui_command_http import _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_model import POLICY, _build_agent, _RecordingModel
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_admission import seed_main
from tests.test_returned_turns import config, counts


@pytest.mark.parametrize("mode", ["mask", "off"])
async def test_retry_replaces_only_its_unanswered_main_question(
    db, client, monkeypatch, detached_reader, mode
):
    monkeypatch.setattr(
        "app.services.ag_ui_read_access.authenticated_actor",
        AsyncMock(
            return_value=replace(
                await override_get_current_user(), is_super_user=OWNER.is_super_user
            )
        ),
    )
    main, body = await seed_main(db)
    cid = main.execution_conversation_id
    prior = (await db.scalars(select(ConversationRun).filter_by(conversation_id=cid))).one()
    await transition_run(db, prior, "completed")
    await config(db, mode)
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", AsyncMock())
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    model = _RecordingModel(
        profile=None,
        responses=[AIMessage(content="정상 응답"), AIMessage(content="반복 응답")],
    )
    tools: list[BaseTool] = [tool(read)]
    args = (model, tools, "System" * 2200)
    graph = (
        _build_agent(
            *args, conversation_gate=replace(POLICY, surface="web_chat"), checkpointer=saver
        )
        if mode == "mask"
        else build_agent(*args, checkpointer=saver)
    )
    worker = "moldy-eg-e-retry"
    before = await counts(db)
    web_command_alphabet = str.maketrans("0123456789abcdef", "bcdfghjklmnpqrtv")

    async def send(original=None, failure=None):
        command_id = "moldy-" + uuid4().hex.translate(web_command_alphabet)
        payload = {**body, "runId": command_id}
        if original:
            payload.update(
                messages=[],
                forwardedProps={
                    "moldy": {
                        **body["forwardedProps"]["moldy"],
                        "operation": "retry",
                        "retryInputId": str(original),
                    }
                },
            )
        response = await client.post(_endpoint(cid), json=payload)
        assert response.status_code == 200, response.text
        if original:
            accepted = await counts(db)
            replay = await client.post(_endpoint(cid), json=payload)
            assert replay.status_code == 200, replay.text
            assert accepted == await counts(db)
        claimed = await claim_next_input(db, conversation_id=cid, context=OWNER)
        assert claimed
        run = claimed.run
        await transition_run(db, run, "running", worker_instance_id=worker)
        fence = claim_run_owner(run, worker)
        await db.commit()
        cfg = {
            "configurable": {"thread_id": str(cid)},
            "metadata": {"moldy_run_id": str(run.id), "moldy_tenant_id": str(OWNER.tenant_id)},
        }
        with run_fence_scope(fence):
            actual = await bind_recoverable_state_input(
                {"messages": claimed.input.input_payload["messages"]}, str(run.id), graph, cfg
            )
        if original:
            assert fence.retry_origin and fence.retry_origin[:2] == (
                str(claimed.input.id),
                str(original),
            )
        else:
            assert not fence.retry_origin
        if failure:
            from app.agent_runtime.run_error_codes import run_error_code

            with pytest.raises(failure) as error:
                await graph.ainvoke(actual, cfg)
            await transition_run(
                db, run, "failed", error_code=run_error_code(error.value, "stream_error")
            )
        else:
            await graph.ainvoke(actual, cfg)
            await transition_run(db, run, "completed")
        await db.commit()
        return claimed.input.id

    url = f"/api/conversations/{cid}"

    async def restored(roles):
        for path in ("/messages", "/ag-ui/snapshot?display=true"):
            history = await client.get(url + path)
            assert history.status_code == 200, history.text
            assert [row["role"] for row in history.json()["messages"]] == roles

    original = await send(failure=MainInputLimitMissing)
    await restored(["user"])
    model.profile = {"max_input_tokens": 8192}
    second = await send(original, MainInputLimitExceeded)
    await restored(["user"])
    assert not model.seen
    model.profile = {"max_input_tokens": 32768}
    retry = await send(second)
    assert len({original, second, retry}) == 3
    assert len(model.seen) == 1
    assert [m.id for m in model.seen[0] if isinstance(m, HumanMessage)] == [str(retry)]
    await restored(["user", "assistant"])
    repeat = await send()
    assert len(model.seen) == 2
    assert [m.id for m in model.seen[1] if isinstance(m, HumanMessage)] == [str(retry), str(repeat)]
    await restored(["user", "assistant"] * 2)
    assert await counts(db) == (before[0] + 4, before[1] + 4, *before[2:])
    runs = (await db.scalars(select(ConversationRun).filter_by(conversation_id=cid))).all()
    assert {r.error_code for r in runs if r.status == "failed"} == {
        "moldy_input_limit_missing",
        "moldy_input_limit_exceeded",
    }


@pytest.mark.parametrize(
    "change",
    [
        "prepared",
        "tool",
        "approval",
        "run",
        "input",
        "thread",
        "child",
        "tenant",
        "marker",
        "ordinary",
        "repeat",
    ],
)
async def test_only_the_bound_unanswered_tail_can_be_replaced(monkeypatch, change):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from langchain_core.messages import ToolMessage
    from langgraph.types import Overwrite

    from app.agent_runtime import langgraph_prepared_stream as prepared
    from app.chat_recovery.fence import MainRetry
    from tests.agent_runtime.test_recovery_checkpoint_graph import context

    fence, cfg, graph_config = context()
    failed_id, failed_run_id, new_id = [str(uuid4()) for _ in range(3)]
    retry = MainRetry(new_id, failed_id, failed_run_id)
    fence = replace(
        fence,
        return_sources=None if change == "ordinary" else (),
        retry_origin=None if change == "repeat" else retry,
    )
    last = HumanMessage(content="같은 질문", id=failed_id)
    if change == "marker":
        last.response_metadata["moldy_recovery_input_run"] = str(uuid4())
    earlier = [
        HumanMessage(content="이전 요청", id=str(uuid4())),
        AIMessage(content="", tool_calls=[{"name": "lookup", "args": {}, "id": "lookup-1"}]),
        ToolMessage(content="결과", tool_call_id="lookup-1"),
        AIMessage(content="이전 응답"),
    ]
    history = [*earlier, last]
    if change == "tool":
        history.extend(earlier[1:3])
    metadata = {"moldy_run_id": failed_run_id, "moldy_tenant_id": str(fence.tenant.tenant_id)}
    if change == "run":
        metadata["moldy_run_id"] = str(uuid4())
    if change == "tenant":
        metadata["moldy_tenant_id"] = str(uuid4())
    if change == "child":
        assert "configurable" in graph_config
        graph_config["configurable"]["checkpoint_ns"] = "child"
    state = SimpleNamespace(
        values={"messages": history},
        metadata=metadata,
        interrupts=("approval",) if change == "approval" else (),
        config={} if change == "thread" else graph_config,
    )
    graph = SimpleNamespace(aget_state=AsyncMock(return_value=state))
    payload = {
        "messages": [
            {
                "role": "user",
                "id": str(uuid4()) if change == "input" else new_id,
                "content": "같은 질문",
            }
        ]
    }
    with run_fence_scope(fence):
        if change == "prepared":

            @asynccontextmanager
            async def dispatch(_):
                yield SimpleNamespace(
                    binding=SimpleNamespace(run_id=fence.run_id),
                    runnable=graph,
                    config=graph_config,
                )

            async def collect(_, *, actual_input, **kwargs):
                assert isinstance(actual_input["messages"], Overwrite)
                updated = actual_input["messages"].value
                assert updated[:-1] == earlier
                assert updated[-1].id == new_id
                assert updated[-1].response_metadata["moldy_recovery_input_run"] == str(
                    fence.run_id
                )
                yield "ready"

            monkeypatch.setattr(prepared, "prepared_dispatch", dispatch)
            monkeypatch.setattr(prepared, "_stream_langgraph_body", collect)
            from unittest.mock import Mock

            stream = prepared._run_prepared_langgraph_stream(cfg, Mock(), stream_input=payload)
            assert [item async for item in stream] == ["ready"]
        else:
            result = await bind_recoverable_state_input(
                payload, str(fence.run_id), graph, dict(graph_config)
            )
            assert isinstance(result["messages"], list) and len(result["messages"]) == 1
    assert history[:5] == [*earlier, last]
