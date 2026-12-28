from collections.abc import Set
from itertools import permutations
from types import SimpleNamespace
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.runtime.connection_guard_order import (
    ApprovalStepSlot,
    GuardedApprovalMiddleware,
)
from app.tool_gateway.names import CALL_NAME, call_name, with_key
from app.tool_gateway.search import KoreanToolRetriever, tool_search

ASK = "깃허브 moldy 저장소에 로그인 오류 이슈를 등록해 줘"
KEY = "provider:mock:github:create_issue"
NAME = with_key("create_issue", "provider", KEY)


def _tool(name: str, description: str, ran: list[str], korean: str = "", server: str = ""):
    async def run(**_: Any) -> str:
        ran.append(name)
        return f"done {name}"

    return StructuredTool.from_function(
        coroutine=run,
        name=name,
        description=description,
        args_schema={"type": "object", "properties": {"title": {"type": "string"}}},
        metadata={"search_text": korean, "server_name": server},
    )


def test_equal_keyword_weights_always_break_ties_by_tool_name():
    tools = [
        _tool(f"choice_{index}", f"{a} {b} {b} {c} {c} {c}", [])
        for index, (a, b, c) in enumerate(permutations(("first", "second", "third")))
    ]
    hits = KoreanToolRetriever(k=len(tools)).retrieve(
        "first second third", list(reversed(tools)), SimpleNamespace(state={"messages": []})
    )
    assert all(hit.score == hits[0].score for hit in hits)
    assert [hit.tool.name for hit in hits] == [tool.name for tool in tools]


def _catalog(ran: list[str]) -> list[BaseTool]:
    provider = [
        _tool(
            with_key(f"action_{n}", "provider", f"provider:mock:app{n}:action_{n}"), f"Do {n}", ran
        )
        for n in range(2_000)
    ]
    return [
        _tool("send_mail", "Send an email message", ran, "메일을 보냅니다.", "mail"),
        _tool("delete_repo", "Delete a GitHub repository", ran, "저장소를 지웁니다.", "github"),
        *provider,
        _tool(NAME, "Create an issue in a repository", ran, "이슈를 새로 등록합니다.", "github"),
    ]


class _Script(BaseChatModel):
    steps: list[AIMessage]
    offered: Any

    @property
    def _llm_type(self) -> str:
        return "script"

    def bind_tools(self, tools: Any, **_: Any) -> Any:
        self.offered.append(tuple(t["name"] if isinstance(t, dict) else t.name for t in tools))
        return self

    def _generate(self, messages: Any, *_: Any, **__: Any) -> ChatResult:
        at = sum(isinstance(message, AIMessage) for message in messages)
        return ChatResult(generations=[ChatGeneration(message=self.steps[at].model_copy())])


def _call(name: str, call_id: str, /, **arguments: Any) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": arguments, "id": call_id}])


def _agent(steps: list[AIMessage], ran: list[str], hidden: Set[str] = frozenset()):
    offered: list[tuple[str, ...]] = []
    tools = _catalog(ran)

    async def catalog(_state: Any, _runtime: Any) -> list[BaseTool]:
        return [tool for tool in tools if tool.name not in hidden]

    graph = create_agent(
        _Script(steps=steps, offered=offered),
        tools=[],
        checkpointer=InMemorySaver(),
        middleware=[
            GuardedApprovalMiddleware(
                interrupt_on={NAME: {"allowed_decisions": ["approve", "reject"]}}
            ),
            ApprovalStepSlot(),
            *tool_search(catalog),
        ],
    )
    return graph, offered


def _ranked(query: str, asked: str, tools: list[BaseTool]) -> list[str]:
    runtime = SimpleNamespace(state={"messages": [HumanMessage(asked)]})
    return [hit.tool.name for hit in KoreanToolRetriever().retrieve(query, tools, runtime)]


def test_a_korean_question_finds_a_tool_described_in_korean():
    assert _ranked("", "이슈 등록 부탁해", _catalog([]))[0] == NAME


def test_an_english_query_finds_a_tool_the_question_does_not_name():
    assert _ranked("send email", "김 대리에게 알려 줘", _catalog([]))[0] == "send_mail"


def test_a_tool_that_declares_no_arguments_is_still_found():
    boards = _tool("list_boards", "List boards", [])
    boards.args_schema = {"type": "object"}
    assert _ranked("list boards", "", [boards]) == ["list_boards"]


def test_the_exact_name_comes_first():
    assert _ranked("delete_repo", "이슈 등록", _catalog([]))[0] == "delete_repo"


@pytest.mark.parametrize(("answer", "times"), [("approve", 1), ("reject", 0)])
async def test_a_found_tool_is_approved_under_its_own_name(answer: str, times: int):
    ran: list[str] = []
    graph, offered = _agent(
        [
            _call("tool_search", "a", query="github create issue"),
            _call("call_tool", "b", name=NAME, arguments={"title": "로그인 오류"}),
            AIMessage("끝"),
        ],
        ran,
    )
    config: Any = {"configurable": {"thread_id": "1"}}
    state = await graph.ainvoke({"messages": [HumanMessage(ASK)]}, config, durability="sync")
    card = state["__interrupt__"][0].value["action_requests"]
    assert [action["name"] for action in card] == [NAME]
    assert not ran
    await graph.ainvoke(
        Command(resume={"decisions": [{"type": answer}]}), config, durability="sync"
    )
    assert ran == [NAME] * times
    assert set(offered) == {("tool_search", "call_tool")}


async def test_a_tool_that_is_not_in_the_catalog_cannot_be_called():
    ran: list[str] = []
    graph, _ = _agent(
        [_call("call_tool", "a", name="delete_repo", arguments={}), AIMessage("끝")],
        ran,
        hidden=frozenset({"delete_repo"}),
    )
    state = await graph.ainvoke(
        {"messages": [HumanMessage("저장소를 지워 줘")]},
        {"configurable": {"thread_id": "1"}},
        durability="sync",
    )
    answers = [message for message in state["messages"] if isinstance(message, ToolMessage)]
    assert not ran
    assert answers[0].status == "error"


async def test_a_tool_taken_away_while_its_card_waits_does_not_run():
    ran: list[str] = []
    hidden: set[str] = set()
    graph, _ = _agent(
        [_call("call_tool", "a", name=NAME, arguments={"title": "x"}), AIMessage("끝")], ran, hidden
    )
    config: Any = {"configurable": {"thread_id": "1"}}
    assert (await graph.ainvoke({"messages": [HumanMessage(ASK)]}, config, durability="sync"))[
        "__interrupt__"
    ]
    hidden.add(NAME)
    state = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "approve"}]}), config, durability="sync"
    )
    assert not ran
    assert [m.status for m in state["messages"] if isinstance(m, ToolMessage)] == ["error"]


def test_a_name_keeps_its_form_and_never_repeats():
    korean = [call_name(name, "http", f"tool:{name}", set()) for name in ("날씨 조회", "환율 조회")]
    assert len(set(korean)) == 2
    assert call_name("send_mail", "mcp", "mcp:1", set()) == "send_mail"
    second = call_name("send_mail", "mcp", "mcp:2", {"send_mail"})
    assert second != "send_mail"
    assert all(CALL_NAME.fullmatch(name) for name in (*korean, second, NAME))
    assert len(with_key("a" * 200, "http", "tool:1")) == 64


def test_search_tracks_the_last_question_and_current_catalog_even_after_a_cache_hit():
    calendar = _tool("event", "create event", [], "일정 등록")
    mail = _tool("mail", "send mail", [], "메일 전송")
    lookup = KoreanToolRetriever()
    runtime = SimpleNamespace(
        state={
            "messages": [HumanMessage("일정 등록"), AIMessage("완료"), HumanMessage("메일 전송")]
        }
    )
    assert lookup.retrieve("", [calendar, mail], runtime)[0].tool is mail
    assert not lookup.retrieve("", [calendar], runtime)
    assert not lookup.retrieve("", [], runtime)
    restored = _tool("mail", "send mail", [], "메일 전송")
    assert lookup.retrieve("", [calendar, restored], runtime)[0].tool is restored
    assert not lookup.retrieve("", [restored], SimpleNamespace(state={"messages": []}))


def test_a_legal_64_character_name_is_stable_and_invalid_names_get_a_resource_specific_suffix():
    boundary = "a" + "b" * 63
    assert call_name(boundary, "http", "tool:old", set()) == boundary
    for source in (boundary + "c", "9월 정산", "외부 호출", ""):
        chosen = call_name(source, "http", "tool:one", set())
        assert CALL_NAME.fullmatch(chosen)
        assert chosen == call_name(source, "http", "tool:one", {"other"})
        assert chosen != call_name(source, "http", "tool:two", set())
        assert len(chosen.rsplit("_", 1)[-1]) == 8
