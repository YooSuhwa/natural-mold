"""Every request to a Claude model says where to keep its cache, in the same four places."""

from __future__ import annotations

import copy
from itertools import pairwise
from typing import Any

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

from app.agent_runtime.claude_cache_marks import asked_once
from app.agent_runtime.gateway_cost import GatewayChatOpenAI
from app.agent_runtime.lease_owned_model_client import LeaseChatOpenAI
from app.agent_runtime.model_provider_registry import ClaudeChatAnthropic, RoutedChatOpenAI
from app.agent_runtime.runtime.instructions import CHAT_HEADING, COMMON
from app.agent_runtime.runtime.prompt_layers import with_cache_marks
from app.agent_runtime.runtime.repeated_steps import NOTICE_NAME
from app.agent_runtime.structured_output import OUTPUT_TOOL
from app.schemas.conversation_gate import DetectionAction
from app.workflows import ai_edit, node_steps
from app.workflows.definition import WorkflowDefinition, empty_definition
from tests.anthropic_wire import THINKING, text, tool_use
from tests.authz.unit_scope_fixture import unit_context
from tests.claude_chat import ClaudeChat
from tests.claude_requests import (
    Request,
    cache_marks,
    misfit_thinking,
    rewritten,
    uncached_ends,
)
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_sent_requests import QUESTION, Talk
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_chats import COST, SALES, _use_prepared_runs
from tests.test_request_prefix_chats import chat as chat
from tests.test_tool_choice import GATEWAY, SUMMARY, Strict
from tests.test_tool_choice import QUESTION as QUESTION_BACK
from tests.test_tool_choice import system_model as system_model

SHARED = f"보고서를 돕습니다.\n\n{COMMON}"
OWN = f"{CHAT_HEADING}\n- 시간대: Asia/Seoul"


@tool
def read_file(path: str) -> str:
    """파일을 읽습니다."""
    return path


@tool
def write_file(path: str) -> str:
    """파일을 씁니다."""
    return path


def calls(*names: str) -> list[Any]:
    asked = [
        {"name": "read_file", "args": {"path": n}, "id": n, "type": "tool_call"} for n in names
    ]
    results = [ToolMessage(f"{name} 내용", tool_call_id=name) for name in names]
    return [AIMessage("", tool_calls=asked), *results]


CHAT = [SystemMessage(f"{SHARED}\n\n{OWN}"), HumanMessage("첫 질문"), *calls("보고서")]
MANY = [f"문서 {number}" for number in range(15)]
CLIENTS = [ClaudeChatAnthropic, GatewayChatOpenAI, RoutedChatOpenAI, LeaseChatOpenAI]


def sent(kind: type, chat: list[Any], *, name: str = "claude-sonnet-5-5", tools: Any = None) -> Any:
    """What ``kind`` sends for ``chat``, in the form of its own API."""
    model = kind(model=name, api_key="x", base_url="https://route.example.test/v1")
    tools = [read_file, write_file] if tools is None else tools
    system, *messages = chat if isinstance(chat[0], SystemMessage) else [None, *chat]
    request = with_cache_marks(
        ModelRequest(
            model=model,
            messages=messages,
            system_message=system,
            tools=tools,
            model_settings={"cache_control": {"type": "ephemeral"}} if kind is CLIENTS[0] else {},
        )
    )
    bound = model.bind_tools(request.tools, **request.model_settings) if tools else model
    given = [*([request.system_message] if system else []), *request.messages]
    return model._get_request_payload(given, **getattr(bound, "kwargs", {}))


def marked(request: dict[str, Any]) -> list[tuple[str, str]]:
    """``cache_marks`` for either form of a request. A tool result is told by its own text."""
    if "system" in request:
        return cache_marks(request)
    first, *rest = request["messages"]
    tools = [{**one, "name": one["function"]["name"]} for one in request.get("tools") or []]
    system = first["content"] if first["role"] == "system" else None
    rest = rest if system else request["messages"]
    said = [{**one, "role": one["role"].replace("tool", "user")} for one in rest]
    return cache_marks({**request, "tools": tools, "system": system, "messages": said})


@pytest.mark.parametrize("kind", CLIENTS)
def test_the_tools_the_shared_rules_and_both_ends_are_marked(kind: type) -> None:
    request = sent(kind, CHAT)

    assert marked(request) == [
        ("tool", "write_file"),
        ("system", SHARED),
        ("user", "첫 질문"),
        ("user", "보고서 내용"),
    ]
    system = request.get("system") or request["messages"][0]["content"]
    assert [block["text"].strip() for block in system] == [SHARED, OWN]


@pytest.mark.parametrize("kind", CLIENTS)
def test_what_one_request_marked_last_is_marked_in_the_next_one(kind: type) -> None:
    """Claude looks for a cache at most twenty blocks before a mark, and this turn adds thirty."""
    chats = [CHAT[:2], CHAT, [*CHAT, *calls(*MANY)]]
    chats.append([*chats[-1], AIMessage("답"), HumanMessage("다음 질문")])
    requests = [marked(sent(kind, chat)) for chat in chats]

    ends = [("user", end) for end in ("첫 질문", "보고서 내용", "문서 14 내용", "다음 질문")]
    assert requests[0][2:] == ends[:1]
    assert [request[2:] for request in requests[1:]] == [
        ends[:2],
        ends[1:3],
        ends[2:],
    ]


@pytest.mark.parametrize("kind", CLIENTS)
def test_a_mark_changes_nothing_that_was_sent_before(kind: type) -> None:
    first, later = sent(kind, CHAT), sent(kind, [*CHAT, *calls("표")])
    for request in (first, later):
        for part in (*request["tools"], *request.get("system", ()), *request["messages"]):
            part.pop("cache_control", None)
            for block in part["content"] if isinstance(part.get("content"), list) else ():
                block.pop("cache_control", None)

    assert first["tools"] == later["tools"] and first.get("system") == later.get("system")
    assert later["messages"][: len(first["messages"])] == first["messages"]


@pytest.mark.parametrize("kind", CLIENTS)
def test_a_note_that_only_this_request_has_is_not_marked(kind: type) -> None:
    note = HumanMessage("같은 단계를 되풀이하고 있습니다.", name=NOTICE_NAME)
    request = sent(kind, [*CHAT, note])

    assert marked(request)[2:] == [("user", "첫 질문"), ("user", "보고서 내용")]


@pytest.mark.parametrize("kind", CLIENTS)
def test_an_empty_result_takes_no_mark(kind: type) -> None:
    request = sent(kind, [*CHAT[:3], ToolMessage("", tool_call_id="보고서")])

    assert marked(request)[2:] == [("user", "첫 질문")]


@pytest.mark.parametrize("kind", CLIENTS)
def test_the_tools_and_messages_of_the_run_stay_as_they_are(kind: type) -> None:
    before = copy.deepcopy(CHAT)
    sent(kind, CHAT)

    assert before == CHAT
    assert not write_file.extras and "cache_control" not in str(CHAT)


def test_an_image_that_ends_the_question_is_marked() -> None:
    image = {"type": "image", "base64": "aGk=", "mime_type": "image/png"}
    asked = HumanMessage([{"type": "text", "text": "이 그림을 봐 줘"}, image])
    request = sent(ClaudeChatAnthropic, [CHAT[0], asked])

    assert marked(request)[2:] == [("user", "image")]


@pytest.mark.parametrize(
    ("name", "chat", "tools"),
    [
        ("gpt-5.5", CHAT, None),
        ("gemini-3.8-flash", CHAT, None),
        ("claude-sonnet-5-5", [SystemMessage("제목을 짓습니다."), HumanMessage("대화")], []),
        ("claude-sonnet-5-5", [HumanMessage("제목을 지어 줘")], None),
    ],
    ids=["gpt", "gemini", "title", "no-instructions"],
)
@pytest.mark.parametrize("kind", CLIENTS[1:])
def test_other_models_and_short_helper_calls_get_no_mark(
    kind: type, name: str, chat: list[Any], tools: Any
) -> None:
    request = sent(kind, chat, name=name, tools=tools)

    assert "cache_control" not in str(request)
    assert request["messages"][-1]["content"] == chat[-1].content


@pytest.mark.parametrize("kind", CLIENTS)
def test_a_run_without_tools_still_marks_its_rules_and_its_end(kind: type) -> None:
    assert marked(sent(kind, CHAT[:2], tools=[])) == [("system", SHARED), ("user", "첫 질문")]


@pytest.mark.parametrize("kind", CLIENTS[1:])
def test_a_request_that_is_asked_once_marks_only_its_tools_and_rules(kind: type) -> None:
    with asked_once():
        request = sent(kind, CHAT)

    assert marked(request) == [("tool", "write_file"), ("system", SHARED)]
    assert [one["content"] for one in request["messages"][1:]] == ["첫 질문", None, "보고서 내용"]
    assert marked(sent(kind, CHAT))[2:] == [("user", "첫 질문"), ("user", "보고서 내용")]


@pytest.mark.parametrize("step", ["model node", "ai edit"])
async def test_a_workflow_marks_only_what_its_next_call_sends_again(
    monkeypatch: pytest.MonkeyPatch, system_model: Any, step: str
) -> None:
    system_model("openai_compatible", GATEWAY)
    name = OUTPUT_TOOL if step == "model node" else ai_edit.TOOL_NAME
    answer = {"summary": "환불 요청"} if step == "model node" else QUESTION_BACK
    server = Strict(text("먼저 글로 답합니다."), tool_use(name, answer))
    with server.serve(monkeypatch, "openai_compatible"):
        if step == "model node":
            ask, _ = await node_steps.system_model(unit_context(TEST_USER_ID))
            await node_steps.ask(ask, "Answer.", "요약해 주세요.", SUMMARY)
        else:
            edit, _ = await ai_edit.system_edit_model(unit_context(TEST_USER_ID))
            draft = WorkflowDefinition.model_validate(empty_definition())
            await ai_edit.propose(draft, [], "고쳐 주세요.", [("user", "안녕")], model=edit)

    first, again = server.bodies
    assert [kind for kind, _ in marked(first)] == ["tool", "system"]
    assert marked(again) == marked(first) and again["messages"][:2] == first["messages"][:2]


def _in_place(requests: list[Request]) -> None:
    """Each request marks its tools, the shared rules, where the last one ended and its own end."""
    assert not rewritten(requests) and not uncached_ends(requests)
    for request in requests:
        tool_end, (kind, rules), *ends = cache_marks(request)
        assert tool_end == ("tool", request["tools"][-1]["name"])
        assert kind == "system" and COMMON in rules and CHAT_HEADING not in rules
        assert request["system"][1]["text"].strip().startswith(CHAT_HEADING)
        assert 1 <= len(ends) <= 2 and {role for role, _ in ends} == {"user"}


@pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])
@pytest.mark.parametrize("protection", [None, "redact", "block"])
async def test_a_chat_is_cached_the_same_way_on_every_path(
    chat: ClaudeChat, protection: DetectionAction | None, prepared: bool
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    if protection:
        await chat.protect(protection)
    await chat.ask(SALES)
    await chat.ask(COST)

    assert len(chat.requests) == 4
    _in_place(chat.requests)
    assert "cache_control" not in str(await chat.stored())
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


async def test_the_main_chat_is_cached_the_same_way(talk: Talk) -> None:
    requests = await talk.post("매출은 얼마인가요?", [QUESTION])
    requests += await talk.reply({"type": "respond", "message": "4분기"})
    requests += await talk.post("고마워요")

    assert len(requests) == 3
    _in_place(requests)


@pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])
async def test_a_helper_is_cached_the_same_way(chat: ClaudeChat, prepared: bool) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    helper = await chat.add_helper()
    for name in (helper, "general-purpose"):
        work = {"subagent_type": name, "description": "비용 자료를 찾아 줘"}
        chat.wire.script = [[THINKING, tool_use("task", work, f"toolu_{name}")]]
        before = len(chat.requests)
        await chat.ask(COST if name == helper else SALES)
        _, *helped, _ = chat.requests[before:]
        assert len(helped) == 2
        _in_place(helped)


@pytest.mark.parametrize("prepared", [False, True], ids=["ordinary", "prepared"])
@pytest.mark.parametrize("protection", [None, "redact"])
@pytest.mark.parametrize("linked", [False, True], ids=["general-purpose", "linked"])
async def test_a_helper_that_repeats_itself_keeps_only_thinking_that_fits(
    chat: ClaudeChat, prepared: bool, protection: DetectionAction | None, linked: bool
) -> None:
    """It is told so only after every other step, or Claude would refuse what it thought then."""
    if prepared:
        await _use_prepared_runs(chat)
    if protection:
        await chat.protect(protection)
    name = await chat.add_helper() if linked else "general-purpose"
    work = {"subagent_type": name, "description": "비용 자료를 찾아 줘"}
    missing = {"file_path": "/conversations/none.md"}
    chat.wire.script = [
        [THINKING, tool_use("task", work, "toolu_task")],
        *([THINKING, tool_use("read_file", missing, f"toolu_{at}")] for at in range(5)),
        [text("찾지 못했습니다.")],
    ]
    run = await chat.ask(COST)
    assert run.status == "completed" and (run.llm_path == "lease" or not prepared)

    _, *helped, _ = chat.requests
    told = ["이미 한 호출과" in str(request["messages"][-1]) for request in helped]
    assert told == [False] * 3 + [True] * 3
    assert not misfit_thinking(chat.requests)
    for before, after in pairwise(helped):
        assert cache_marks(before)[-1] in cache_marks(after)


@pytest.mark.parametrize("protection", [None, "redact"])
async def test_a_run_that_repeats_itself_is_cached_up_to_what_is_kept(
    chat: ClaudeChat, protection: DetectionAction | None
) -> None:
    """It is told so at the end of the request, and the next one has no such text."""
    if protection:
        await chat.protect(protection)
    missing = {"file_path": "/conversations/none.md"}
    chat.wire.script = [
        *([THINKING, tool_use("read_file", missing, f"toolu_{at}")] for at in range(5)),
        [text("찾지 못했습니다.")],
    ]
    await chat.ask(SALES)
    await chat.ask(COST)

    ends = [request["messages"][-1]["content"][-1] for request in chat.requests]
    assert [end["type"] for end in ends[:6]] == ["text", *["tool_result"] * 2, *["text"] * 3]
    assert all("cache_control" not in end for end in ends[3:6])
    for before, after in pairwise(chat.requests):
        assert cache_marks(before)[-1] in cache_marks(after)
        assert len(cache_marks(after)) == 4
