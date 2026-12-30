"""A main run refuses a tool it cannot use at once, and a stopped branch can still go on."""

from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.moldy_draft_tool import tool as draft_tool
from app.agent_runtime.moldy_platform import tool as platform_tool
from app.agent_runtime.runtime_agent_builder import build_agent
from app.approvals.moldy_access import DRAFT
from app.approvals.tool_modes import ToolApprovalPlan
from app.async_tasks.results import deliver_result
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.models.conversation_run import ConversationRun
from app.schemas.moldy import MainContext
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.moldy_context import pin_main_read, resolve_main_target
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_model import _config, _RecordingModel
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_same_requests import CTX
from tests.test_moldy_same_requests import branch as branch
from tests.test_moldy_same_requests import branches as branches
from tests.test_moldy_same_requests import chat as chat
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


async def called(fence: RunFence, question: str, name: str, args: dict) -> ToolMessage:
    call = {"name": name, "id": "call", "args": args}
    model = _RecordingModel(
        profile={"max_input_tokens": 128_000},
        responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="끝")],
    )
    with run_fence_scope(fence):
        graph = build_agent(
            model,
            [platform_tool(AsyncMock()), draft_tool()],
            "System",
            interrupt_on={DRAFT: {"allowed_decisions": ["approve", "reject"]}},
            tool_approval=ToolApprovalPlan("chat", defaults=True),
            checkpointer=InMemorySaver(),
        )
        asked = [HumanMessage(id=question, content="질문")]
        result = await graph.ainvoke({"messages": asked}, _config(), durability="sync")
    assert "__interrupt__" not in result
    assert isinstance(result["messages"][-1], AIMessage)
    (answer,) = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    return answer


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize(
    ("name", "args"),
    [
        (DRAFT, {"text": "원문"}),
        ("write_file", {"file_path": "/a.md", "content": "원문"}),
        ("moldy_platform_read", {"kind": "skill"}),
        ("task", {"description": "조사", "subagent_type": "general-purpose"}),
    ],
)
async def test_a_result_notice_refuses_every_tool_without_stopping(db, ended, name, args):
    assert await deliver_result(db, ended, CTX)
    await db.commit()
    claimed = await claim_next_input(db, conversation_id=ended.parent_conversation_id, context=CTX)
    assert claimed
    await transition_run(db, claimed.run, "running", worker_instance_id="refused-tools")
    fence = claim_run_owner(claimed.run, "refused-tools")
    await db.commit()
    assert fence.main_view == claimed.run.agent_id
    answer = await called(fence, "result", name, args)
    assert (answer.name, answer.status, answer.content) == (name, "error", '{"unavailable":true}')


@pytest.mark.parametrize("branch", ["edit", "regenerate"], indirect=True)
async def test_a_branch_refuses_a_draft_without_an_approval_card(branch):
    _, fence, history = branch
    answer = await called(fence, history.value[-1].id, DRAFT, {"text": "원문"})
    assert (answer.status, answer.content) == ("error", '{"saved":false,"code":"ACCESS_CHANGED"}')


@pytest.mark.parametrize("branch", ["edit", "regenerate"], indirect=True)
async def test_a_branch_that_became_the_current_one_can_be_resumed(chat, branches, branch):
    run, _, history = branch
    await branches.settle(run, history)
    resume = ConversationRun(
        source="resume",
        conversation_id=run.conversation_id,
        parent_run_id=run.id,
        agent_id=run.agent_id,
    )
    await pin_main_read(chat.db, CTX, resume)
    assert resume.metadata_json
    marker = MainContext.model_validate(resume.metadata_json["moldy_platform_read"])
    assert await resolve_main_target(chat.db, CTX, run.conversation_id, marker)
