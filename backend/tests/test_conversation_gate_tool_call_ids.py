"""A tool call goes on when its provider's ID looks private, and that ID stays nowhere."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import LLMResult
from langchain_core.tools import tool

from app.agent_runtime.protocol_events import stored_protocol_event
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.native_stream import NativeMessageGate
from app.conversation_gate.runtime_ids import new_model_call_id
from tests.test_conversation_gate_team_members import SECRET, ApprovalTeam, Team, said
from tests.test_conversation_gate_team_members import approval_team as approval_team

RANDOM = "toolu_01zpPi5eOhmLM07kg7mLY5Yx"
ORDINARY = "toolu_01abcdefghijkABCDEFGHIJk"
PRIVATE = ["010-1234-5678", "call_01012345678", "900101-1234567", SECRET]
QUESTION = {"messages": [HumanMessage("확인해 주세요", id=str(new_model_call_id()))]}


def _call(ident: str, name: str = "lookup", **args: Any) -> dict[str, Any]:
    return {"id": ident, "name": name, "args": args or {"topic": "주간 계획"}}


@pytest.fixture
def looked_up() -> list[str]:
    return []


@pytest.fixture
def lookup(looked_up: list[str]) -> Any:
    @tool
    def lookup(topic: str) -> str:
        """Look up."""
        looked_up.append(topic)
        return f"담당자는 {SECRET} 입니다"

    return lookup


@pytest.mark.parametrize("ident", [RANDOM, *PRIVATE])
async def test_the_call_runs_once_under_an_id_of_our_own(
    ident: str, lookup: Any, looked_up: list[str]
) -> None:
    team = Team()
    graph, config = team.build(lead=[said("", _call(ident)), said("끝")], tools=[lookup])

    done = await graph.ainvoke(QUESTION, config, durability="sync")

    assert looked_up == ["주간 계획"] and done["messages"][-1].content == "끝"
    [proposal] = [m for m in done["messages"] if isinstance(m, AIMessage) and m.tool_calls]
    [result] = [m for m in done["messages"] if isinstance(m, ToolMessage)]
    assert result.tool_call_id == proposal.tool_calls[0]["id"] != ident
    assert ident not in repr([done, team.saved(), team.models[0].seen])


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_team_member_that_waits_for_a_person_keeps_the_new_ids(
    approval_team: ApprovalTeam, decision: str
) -> None:
    team = approval_team
    await team.start()
    task = _call(RANDOM, "task", description="확인", subagent_type="helper")
    graph, config = team.build(lead=[said("", task)], member=[said("", _call(PRIVATE[0]))])

    asked = await graph.ainvoke(QUESTION, config, durability="sync")
    assert team.ran == []
    done = await team.answer(asked, {"type": decision})

    assert team.ran == (["주간 계획"] if decision == "approve" else [])
    assert done["messages"][-1].content == "끝"
    [proposal] = [m for m in done["messages"] if isinstance(m, AIMessage) and m.tool_calls]
    [result] = [m for m in done["messages"] if isinstance(m, ToolMessage)]
    assert result.tool_call_id == proposal.tool_calls[0]["id"] != RANDOM
    kept = repr([asked, done, team.saved(), [model.seen for model in team.models]])
    assert RANDOM not in kept and PRIVATE[0] not in kept


async def test_an_ordinary_id_stays_as_the_provider_gave_it(lookup: Any) -> None:
    team = Team()
    graph, config = team.build(lead=[said("", _call(ORDINARY)), said("끝")], tools=[lookup])

    done = await graph.ainvoke(QUESTION, config, durability="sync")

    [result] = [m for m in done["messages"] if isinstance(m, ToolMessage)]
    assert result.tool_call_id == ORDINARY


def _anthropic(ident: str) -> AIMessage:
    use = {"type": "tool_use", "id": ident, "name": "lookup", "input": {"topic": "주간 계획"}}
    content: list[Any] = [{"type": "text", "text": "찾아볼게요"}, use]
    return AIMessage(content, tool_calls=[_call(ident)], id=str(new_model_call_id()))


def _openai(ident: str) -> AIMessage:
    function = {"name": "lookup", "arguments": '{"topic": "주간 계획"}'}
    raw = {"tool_calls": [{"id": ident, "type": "function", "function": function}]}
    reply = said("찾아볼게요", _call(ident))
    return reply.model_copy(update={"additional_kwargs": raw})


@pytest.mark.parametrize("reply", [_anthropic, _openai], ids=["anthropic", "openai"])
@pytest.mark.parametrize("ident", [RANDOM, PRIVATE[0]])
async def test_the_stream_shows_the_same_new_id(ident: str, reply: Any, lookup: Any) -> None:
    team = Team()
    graph, config = team.build(lead=[reply(ident), said("끝")], tools=[lookup])
    gate = NativeMessageGate(team.policy)
    shown: list[dict[str, Any]] = []

    async for message, _ in graph.astream(
        QUESTION, config, stream_mode="messages", durability="sync"
    ):
        event = stored_protocol_event(
            method="messages",
            seq=len(shown),
            run_id=str(uuid.uuid4()),
            thread_id="thread",
            data=message.model_dump(),
        )
        shown += [frame["data"] for frame in await gate.project(event)]  # type: ignore[misc]

    [call] = [call for frame in shown for call in frame.get("tool_calls", ())]
    [saved] = [
        m.tool_calls[0]["id"]
        for m in (await graph.aget_state(config)).values["messages"]
        if isinstance(m, AIMessage) and m.tool_calls
    ]
    assert call["id"] == saved != ident
    assert ident not in repr(shown)


class _Answers(AsyncCallbackHandler):
    def __init__(self) -> None:
        self.seen: list[LLMResult] = []

    async def on_llm_end(self, response: LLMResult, **_kwargs: Any) -> None:
        self.seen.append(response)


def _responses_api(ident: str) -> AIMessage:
    """LangChain keeps what a provider says about a call under the call's ID."""
    extra = {"__openai_function_call_ids__": {ident: "fc_abc"}}
    return said("", _call(ident)).model_copy(update={"additional_kwargs": extra})


@pytest.mark.parametrize("reply", [_anthropic, _openai, _responses_api])
@pytest.mark.parametrize("ident", [RANDOM, PRIVATE[0]])
async def test_the_model_callbacks_never_see_the_old_id(
    ident: str, reply: Any, lookup: Any, looked_up: list[str]
) -> None:
    team = Team()
    graph, config = team.build(lead=[reply(ident), said("끝")], tools=[lookup])
    answers = _Answers()

    await graph.ainvoke(QUESTION, {**config, "callbacks": [answers]}, durability="sync")

    assert looked_up == ["주간 계획"] and len(answers.seen) == 2
    assert ident not in repr(answers.seen)


async def test_what_the_call_says_is_checked_as_before(lookup: Any, looked_up: list[str]) -> None:
    team = Team()
    call = _call(RANDOM, topic=f"{SECRET} 010-1234-5678")
    graph, config = team.build(lead=[said(f"{SECRET} 확인", call), said("끝")], tools=[lookup])

    done = await graph.ainvoke(QUESTION, config, durability="sync")

    [topic] = looked_up
    assert SECRET not in topic and "010-1234-5678" not in topic
    kept = repr([done, team.saved(), team.models[0].seen])
    assert SECRET not in kept and "010-1234-5678" not in kept


async def test_a_blocking_company_still_stops_private_arguments(
    lookup: Any, looked_up: list[str]
) -> None:
    team = Team(action="block")
    lead: list[BaseMessage] = [said("", _call(RANDOM, topic=SECRET)), said("끝")]
    graph, config = team.build(lead=lead, tools=[lookup])

    with pytest.raises(GateRejected):
        await graph.ainvoke(QUESTION, config, durability="sync")

    assert looked_up == []


@pytest.mark.parametrize("same", [RANDOM, PRIVATE[0]])
async def test_two_calls_with_one_id_are_still_refused(
    same: str, lookup: Any, looked_up: list[str]
) -> None:
    team = Team()
    graph, config = team.build(lead=[said("", _call(same), _call(same))], tools=[lookup])

    with pytest.raises(GateRejected):
        await graph.ainvoke(QUESTION, config, durability="sync")

    assert looked_up == []


@pytest.mark.parametrize("ident", ["", "call\n010-1234-5678", "0" * 256])
async def test_an_id_no_provider_makes_is_still_refused(
    ident: str, lookup: Any, looked_up: list[str]
) -> None:
    team = Team()
    graph, config = team.build(lead=[said("", _call(ident))], tools=[lookup])

    with pytest.raises(GateRejected):
        await graph.ainvoke(QUESTION, config, durability="sync")

    assert looked_up == []
