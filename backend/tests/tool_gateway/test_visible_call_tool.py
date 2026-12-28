"""``call_tool`` also runs a tool the model already sees, after the same approval."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_agent_builder import build_agent
from app.approvals.asked_calls import asked_cards_scope
from app.chat_recovery.fence import run_fence_scope
from app.guardrails.tool_risk import ToolPolicy, ToolRiskPolicy
from app.models.conversation_run import ConversationRunToolReceipt
from app.tool_gateway.contracts import ToolCallContext
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from app.tools.keys import ToolRef, attach_tool_ref, ref_of
from tests.agent_runtime.test_interrupted_calls import _chat, _turn
from tests.authz.f05_support import secret
from tests.authz.g03_support import seed_conversation
from tests.test_approval_requests import _interrupted_run
from tests.test_asked_calls import cards
from tests.test_asked_calls import saver as saver
from tests.tool_gateway.test_grant_dispatch import Delivery
from tests.tool_gateway.test_grant_graph import _resume, _where
from tests.tool_gateway.test_names import registered
from tests.tool_gateway.test_search_budget import ASKS, PROFILE, _config, _long_tools
from tests.tool_gateway.test_tool_search import ASK, NAME, _call, _Script

STEPS = [
    _call("call_tool", "first", name=NAME, arguments={"title": "하나"}),
    _call("call_tool", "second", name=NAME, arguments={"title": "둘"}),
    _call("tool_search", "again", query=NAME),
    AIMessage("완료"),
]
used_or_pinned = pytest.mark.parametrize("pinned", [False, True], ids=["used", "pinned"])


def _agent(tools: list[Any], saver: Any, **options: Any) -> tuple[Any, list[Any]]:
    model = _Script(steps=options.pop("steps", STEPS), offered=[], profile=PROFILE)
    options = {"interrupt_on": ASKS, "checkpointer": saver, **options}
    return build_agent(model, tools, "돕습니다.", **options), model.offered


def _tools(ran: list[str], *, pinned: bool) -> list[Any]:
    tools = _long_tools(ran)
    attach_tool_ref(tools[-1], ToolRef(ref_of(tools[-1]).key, NAME, pinned=pinned))
    return tools


@used_or_pinned
async def test_each_call_of_a_visible_tool_asks_with_its_name_and_account(
    db: AsyncSession, saver: InMemorySaver, pinned: bool
) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    source, account = registered("이슈 등록"), await secret(db, run.user_id, "synthetic-material")
    run.run_source, account.name, source.credential_id = "CHAT", "독서 모임 계정", account.id
    db.add(source)
    await db.commit()
    sender = Delivery()
    sender.kind, key = "http", f"tool:{source.id}"
    sender.descriptor = replace(
        sender.descriptor,
        executor="http",
        call_name=NAME,
        resource_key=key,
        source_name=source.definition_key,
    )
    ctx = ToolCallContext(
        tenant_id=str(run.tenant_id),
        org_id=str(run.org_id),
        user_id=str(run.user_id),
        credential_id=str(account.id),
    )
    tool = GatewayTool(sender.descriptor, Gateway(sender, timeout_seconds=30), ctx)
    attach_tool_ref(tool, ToolRef(key, NAME, pinned=pinned))
    graph, offered = _agent([*_long_tools([])[:-1], tool], saver)
    state = await graph.ainvoke({"messages": [HumanMessage(ASK)]}, _where(run), durability="sync")
    for sent, title in ([], "하나"), (["first"], "둘"):
        [asked] = state["__interrupt__"]
        [card] = asked.value["action_requests"]
        assert (card["name"], card["args"]) == (NAME, {"title": title})
        assert (card["account_label"], sender.sent) == (account.name, sent)
        run, approve = await _resume(db, run, asked)
        with asked_cards_scope(await cards()):
            state = await graph.ainvoke(approve, _where(run), durability="sync")
    *_, found, answer = state["messages"]
    assert (sender.sent, found.name, answer.text) == (["first", "second"], "tool_search", "완료")
    assert NAME in found.text
    assert [NAME in names for names in offered] == [pinned, True, True, True]


@used_or_pinned
@pytest.mark.parametrize("end", ["reject", "withdraw"])
async def test_a_refused_or_withdrawn_visible_tool_does_not_run_again(
    pinned: bool, end: str
) -> None:
    ran: list[str] = []
    tools, saver, config = _tools(ran, pinned=pinned), InMemorySaver(), _config()
    graph, _ = _agent(tools, saver)
    approve = Command(resume={"decisions": [{"type": "approve"}]})
    await graph.ainvoke({"messages": [HumanMessage(ASK)]}, config, durability="sync")
    state = await graph.ainvoke(approve, config, durability="sync")
    assert state.get("__interrupt__") and ran == [NAME]
    if end == "withdraw":
        graph, _ = _agent(tools[:-1], saver)
        state = await graph.ainvoke(approve, config, durability="sync")
    else:
        reject = Command(resume={"decisions": [{"type": "reject"}]})
        state = await graph.ainvoke(reject, config, durability="sync")
    second, found = [m for m in state["messages"] if isinstance(m, ToolMessage)][-2:]
    assert (second.tool_call_id, second.status, ran) == ("second", "error", [NAME])
    assert (NAME in found.text) is (end == "reject")


@used_or_pinned
async def test_call_tool_cannot_reach_a_tool_the_company_blocks(pinned: bool) -> None:
    ran: list[str] = []
    tools = _tools(ran, pinned=pinned)
    off = ToolRiskPolicy(actions={}, tools={ref_of(tools[-1]).key: ToolPolicy(enabled=False)})
    before = _call(NAME, "before")
    steps = [before, STEPS[0], AIMessage("완료")]
    graph, offered = _agent(tools, InMemorySaver(), tool_risk=off, steps=steps)
    used = [HumanMessage(ASK), before, ToolMessage("완료", name=NAME, tool_call_id="before")]
    state = await graph.ainvoke({"messages": used}, _config(), durability="sync")
    *_, refused, answer = state["messages"]
    assert (refused.status, answer.text, ran) == ("error", "완료", [])
    assert not any(NAME in names for names in offered)


@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param(_call("call_tool", "wrong", name="isue_create", arguments={}), id="name"),
        pytest.param(_call("call_tool", "wrong", name="", arguments={}), id="no name"),
        pytest.param(_call("call_tool", "wrong", name=NAME, arguments={}), id="arguments"),
        pytest.param(_call("tool_search", "wrong"), id="query"),
    ],
)
async def test_a_mistaken_search_call_is_answered_and_the_chat_goes_on(
    db: AsyncSession, wrong: AIMessage
) -> None:
    """Such a call sends nothing, so nobody has to check what the other side did."""
    ran: list[str] = []
    tools, chat, saver = _long_tools(ran), await _chat(db), InMemorySaver()
    tools[-1].args_schema["required"] = ["title"]
    config: Any = {"configurable": {"thread_id": str(chat.id)}}
    with run_fence_scope(await _turn(db, chat)):
        graph, _ = _agent(tools, saver, steps=[wrong, STEPS[0], AIMessage("완료")])
        state = await graph.ainvoke({"messages": [HumanMessage(ASK)]}, config, durability="sync")
    answer = state["messages"][-2]
    assert (answer.tool_call_id, answer.status) == ("wrong", "error")
    [asked] = state["__interrupt__"]
    [card] = asked.value["action_requests"]
    assert (card["name"], card["args"], ran) == (NAME, {"title": "하나"}, [])
    receipt = ConversationRunToolReceipt
    outcome = await db.scalar(select(receipt.outcome).where(receipt.tool_call_id == "wrong"))
    assert outcome == "refused"
