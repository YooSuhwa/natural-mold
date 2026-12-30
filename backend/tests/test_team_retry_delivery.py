"""A teammate's report reaches the model although the request has to be sent again."""

from __future__ import annotations

from typing import Any

import httpx2
import openai
import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.chat_recovery.fence import run_fence_scope
from app.models.team import Delivery
from app.team.live import TeamModelMiddleware
from app.team.messages import send
from app.team.tools import tools
from app.tenancy.checkpoint_audit import run_configurable
from tests.test_team_runtime import priced

__all__ = ["priced"]
pytestmark = pytest.mark.usefixtures("enable_team_messaging")

CALL = {"name": "list_teammates", "args": {}, "id": "call_1"}
FAILURES = {
    "provider-503": openai.InternalServerError(
        "overloaded",
        response=httpx2.Response(
            503, request=httpx2.Request("POST", "https://gateway.example.test")
        ),
        body=None,
    ),
    "blank": AIMessage("", id="first"),
    "cut-call": AIMessage(
        "", id="first", tool_calls=[CALL], response_metadata={"finish_reason": "length"}
    ),
}


class _Model(FakeMessagesListChatModel):
    """Answer or raise in turn, and keep the reports that each request holds."""

    script: list[Any]
    seen: list[list[str]] = []
    offered: list[set[str]] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> _Model:
        self.offered.append({t.name for t in tools})
        return self

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        said = _human_text(messages)
        self.seen.append(
            [name for name in ("first report", "late report") for _ in range(said.count(name))]
        )
        step = self.script[len(self.seen) - 1]
        if isinstance(step, Exception):
            raise step
        self.responses, self.i = [step], 0
        return super()._generate(messages, *args, **kwargs)


def _human_text(messages: Any) -> str:
    return "\n".join(str(m.content) for m in messages if isinstance(m, HumanMessage))


async def _run(root: Any, script: list[Any], *middleware: Any) -> tuple[_Model, list[Any]]:
    model = _Model(responses=[], script=script, seen=[], offered=[])
    from langchain.agents.middleware import ModelRetryMiddleware

    from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware

    retries = [
        ModelRetryMiddleware(max_retries=1, initial_delay=0),
        EmptyContentRetryMiddleware(max_retries=1),
    ]
    graph = create_agent(
        model,
        tools=tools(child=False),
        middleware=[*retries, *middleware, TeamModelMiddleware()],
        checkpointer=InMemorySaver(),
    )
    fence = root.fence
    scope = run_configurable(str(fence.conversation_id), fence.run_id, fence.tenant.tenant_id)
    with run_fence_scope(fence):
        result = await graph.ainvoke(
            {"messages": [HumanMessage("task")]}, {"configurable": scope}, durability="sync"
        )
    return model, result["messages"]


@pytest.mark.parametrize("failure", FAILURES)
async def test_a_report_is_in_the_second_request_and_is_read_once(
    db: Any, priced: Any, failure: str
) -> None:
    root, sender, _ = priced
    report = await send(db, sender, "one", "report", "first report", to=root.task_id)
    await db.commit()

    model, messages = await _run(root, [FAILURES[failure], AIMessage("done", id="second")])

    assert model.seen == [["first report"], ["first report"]]
    assert messages[-1].content == "done"
    await db.refresh(report)
    assert (report.state, report.model_output_id) == ("consumed", "second")
    assert report.read_at is not None
    delivery = (await db.scalars(select(Delivery))).one()
    assert (delivery.active, delivery.state) == (False, "consumed")


async def test_the_model_can_answer_a_question_in_the_second_request(db: Any, priced: Any) -> None:
    root, sender, _ = priced
    await send(db, sender, "one", "question", "first report", to=root.task_id)
    await db.commit()

    model, _ = await _run(root, [FAILURES["blank"], AIMessage("done", id="second")])

    assert model.seen == [["first report"], ["first report"]]
    assert all("reply_team_message" in names for names in model.offered)


async def test_the_next_step_still_has_the_report_that_was_read_once(db: Any, priced: Any) -> None:
    root, sender, _ = priced
    report = await send(db, sender, "one", "report", "first report", to=root.task_id)
    await db.commit()

    model, _ = await _run(
        root,
        [FAILURES["blank"], AIMessage("", id="second", tool_calls=[CALL]), AIMessage("done")],
    )

    assert model.seen == [["first report"]] * 3
    await db.refresh(report)
    assert (report.state, report.model_output_id) == ("consumed", "second")
    assert (await db.scalars(select(Delivery.state))).all() == ["consumed"]


async def test_a_report_that_arrives_between_the_requests_waits_for_the_next_step(
    db: Any, priced: Any
) -> None:
    """One delivery is open at a time, so the second request holds only what the first one did."""
    from langchain.agents.middleware import AgentMiddleware

    root, sender, other = priced
    await send(db, sender, "one", "report", "first report", to=root.task_id)
    await db.commit()

    class Arrives(AgentMiddleware):
        sent = False

        async def awrap_model_call(self, request: Any, handler: Any) -> Any:
            response = await handler(request)
            if not self.sent:
                self.sent = True
                await send(db, other, "two", "report", "late report", to=root.task_id)
                await db.commit()
            return response

    model, messages = await _run(
        root,
        [FAILURES["blank"], AIMessage("", id="second", tool_calls=[CALL]), AIMessage("done")],
        Arrives(),
    )

    assert model.seen == [["first report"], ["first report"], ["first report", "late report"]]
    assert messages[-1].content == "done"
