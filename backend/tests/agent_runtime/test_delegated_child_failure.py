"""A failed subagent in a chat that keeps receipts answers its parent (the graph path)."""

from typing import Any

import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from sqlalchemy import select

from app.agent_runtime.runtime.repeated_steps import STOP_AT, RepeatedStepsGuard
from app.agent_runtime.runtime_component_builder import build_agent
from app.models.conversation_child_task import ConversationChildTask
from app.models.execution_contract import Effect
from tests.agent_runtime.test_delegated_run_resume import (
    BUILT_IN,
    ROLE,
    ScriptedModel,
    call,
    decided,
    delegated_chat,
)
from tests.agent_runtime.test_delegated_run_resume import instructions as instructions
from tests.sqlite_test_engine import TestSession


class Breaking(ScriptedModel):
    """Answers its script, then the provider times out."""

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        if self.i >= len(self.responses) - 1:
            raise openai.APITimeoutError(request=httpx2.Request("POST", "https://api.example.test"))
        return super()._generate(*args, **kwargs)


def _returned(result: dict[str, Any]) -> ToolMessage:
    [answer] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    return answer


@pytest.mark.parametrize("instructions", [True, False], indirect=True, ids=["tracked", "untracked"])
@pytest.mark.parametrize("role", [ROLE, BUILT_IN])
async def test_a_child_that_fails_after_a_write_warns_the_parent_about_it(
    db, instructions, role
) -> None:
    chat = await delegated_chat(db, role)
    chat.child = Breaking(responses=[call("send_report", "send-1", text="first"), AIMessage("x")])
    fence = await chat.start(chat.seeded.run_id)
    result = await chat.invoke(fence, {"messages": [HumanMessage("Report")]})
    fence = await chat.answer(fence, await chat.pause(fence, result))
    result = await chat.invoke(fence, decided("approve"))

    assert result["messages"][-1].content == "All done"
    answer = _returned(result)
    assert answer.status == "error" and "이미 처리된 내용" in answer.content
    assert chat.sent == ["first"]
    effects = {e.call_id: e.state for e in await db.scalars(select(Effect))}
    assert effects == {"delegate": "completed", "send-1": "completed"}
    async with TestSession() as session:
        tasks = [t.status for t in await session.scalars(select(ConversationChildTask))]
    assert tasks == (["failed"] if instructions and role == ROLE else [])


@pytest.mark.parametrize("role", [ROLE, BUILT_IN])
async def test_a_child_that_fails_at_once_answers_the_parent(db, role) -> None:
    chat = await delegated_chat(db, role)
    chat.child = Breaking(responses=[AIMessage("x")])
    fence = await chat.start(chat.seeded.run_id)
    result = await chat.invoke(fence, {"messages": [HumanMessage("Report")]})
    assert result["messages"][-1].content == "All done"
    assert _returned(result).status == "error"
    effects = {e.call_id: e.state for e in await db.scalars(select(Effect))}
    assert effects == {"delegate": "completed"}


async def test_the_built_in_child_that_goes_in_circles_answers_the_parent() -> None:
    """Deep Agents makes this subagent itself, from the model and the tools of the parent."""

    @tool
    def look(path: str) -> str:
        """Look at a folder."""
        return "empty"

    model = ScriptedModel(
        responses=[
            call("task", "delegate", description="Look", subagent_type=BUILT_IN),
            *[call("look", f"look-{i}", path="/") for i in range(STOP_AT)],
            AIMessage(id="root-done", content="All done"),
        ]
    )
    graph = build_agent(model, [look], "Delegate it.", middleware=[RepeatedStepsGuard()])
    result = await graph.ainvoke({"messages": [HumanMessage("Look")]}, {"recursion_limit": 100})
    assert result["messages"][-1].content == "All done"
    answer = _returned(result)
    assert answer.status == "error" and "되풀이" in answer.content
