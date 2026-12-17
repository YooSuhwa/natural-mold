from typing import TypedDict

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_config
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.agent_runtime import delegated_child_control as control
from app.chat_recovery.fence import run_fence_scope
from app.models.conversation_child_task import ConversationChildTask
from app.models.team import Task
from app.services.execution_contract.identity import ContractError
from app.team.continuation import park, receive, reserve_reply, resume_scope
from app.team.delivery import dispatch
from app.team.messages import send
from app.tenancy.checkpoint_audit import run_configurable
from tests.execution_contract.test_effects import owned
from tests.test_team_delivery import QUOTE
from tests.test_team_messages import members

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


class State(TypedDict):
    phase: str


@pytest.mark.usefixtures("quoted_team_budget")
async def test_native_child_wait_binds_reply_to_one_interrupt(db):
    saver = InMemorySaver()
    run, actor, fence = await owned(db)
    run.run_source = "CHAT"
    await db.commit()
    calls = []
    created = []

    async def node(state):
        if not created:
            ns = get_config().get("configurable", {})["checkpoint_ns"].split("|")[0]
            root, child = await members(db, run, actor, fence, 1, namespace=ns)
            q = await send(
                db, child, "question", "question", "어느 지역?", to=root.task_id, required=True
            )
            await db.commit()
            created.append((root, child, q))
        item = receive(created[0][2].id)
        calls.append(item.body)
        return {"phase": "received"}

    child_graph = (
        StateGraph(State)
        .add_node("team_wait", node)
        .add_edge(START, "team_wait")
        .add_edge("team_wait", END)
        .compile()
    )
    graph = (
        StateGraph(State)
        .add_node("tools", child_graph)
        .add_edge(START, "tools")
        .add_edge("tools", END)
        .compile(checkpointer=saver)
    )
    cfg: RunnableConfig = {
        "configurable": {
            **run_configurable(str(fence.conversation_id), run.id, fence.tenant.tenant_id),
            "lc_subagent_tool_call_id": "delegate-0",
        }
    }
    with run_fence_scope(fence):
        result = await graph.ainvoke({"phase": "start"}, cfg, durability="sync")
        root, child, q = created[0]
        assert result["__interrupt__"] and not calls
        assert await park(db, child, saver, q.id) == "waiting"
        await db.commit()
        task = await db.get_one(Task, child.task_id)
        assert task.interrupt == result["__interrupt__"][0].id
        reply = await send(db, root, "reply", "reply", "국내만", question_id=q.id)
        await db.commit()
        blob = await reserve_reply(db, child, saver, reply.id, QUOTE)
        await db.commit()
        assert "국내만" not in blob
        row = (await db.scalars(select(ConversationChildTask))).one()
        lifecycle = control.ChildTaskLifecycle(
            fence.tenant, fence.conversation_id, row.child_agent_id, row.role, recovery_pin="a" * 64
        )
        token = control._invocation.set(
            control._Invocation(lifecycle, row.id, run.id, row.tool_call_id, row.checkpoint_ns)
        )
        try:
            with pytest.raises(ContractError):
                await dispatch(db, child, reply.id)
            await db.commit()
            with pytest.raises(ContractError):
                async with resume_scope(child, saver, reply.id, blob[1:]):
                    pytest.fail("tampered seal")
            async with resume_scope(child, saver, reply.id, blob) as command:
                result = await graph.ainvoke(command, cfg, durability="sync")
            assert result["phase"] == "received" and len(calls) == 1 and "국내만" in calls[0]
            with pytest.raises(ContractError):
                async with resume_scope(child, saver, reply.id, blob):
                    pytest.fail("double resume")
        finally:
            control._invocation.reset(token)
