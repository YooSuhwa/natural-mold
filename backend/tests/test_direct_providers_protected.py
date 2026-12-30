"""Gemini and OpenAI's Responses API answer in a web chat that checks its text."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.chat_steer_model_delivery import steer_message_id
from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.runtime_agent_builder import build_agent
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.runtime_ids import new_model_call_id, new_web_steer_id
from app.schemas.conversation_graph_input import STEER_INPUT_MARKER, STEER_POSITION
from tests.anthropic_wire import (
    REDACTED,
    THINKING,
    AnthropicWire,
    direct_claude,
    text,
    tool_use,
)
from tests.anthropic_wire import SIGNATURE as CLAUDE_SIGNATURE
from tests.authz.lease_provider_wire import model_for
from tests.provider_wire import (
    PHONE_RESPONSE,
    SIGNATURE,
    GeminiWire,
    ResponsesWire,
    answered_by,
    connect,
)

pytestmark = pytest.mark.filterwarnings(
    "ignore:The v3 streaming protocol on Pregel is experimental"
)
CASES = {
    "gemini-2.5": (GeminiWire, "gemini-2.5-flash"),
    "gemini-3": (GeminiWire, "gemini-3-pro-preview"),
    "responses": (ResponsesWire, "gpt-5.2-pro"),
}
THOUGHT = "생각하는 중"
CLAUDE = {
    "claude": {**THINKING, "thinking": THOUGHT},
    "claude-redacted": REDACTED,
}
PHONE_AI = "lc_run--deadcafe-abcd-7bad-8fac-a01012345678"
PHONE_TOOL = "deadcafe-abcd-4bad-8fac-a01012345679"
PHONE_CALL = "deadcafe-abcd-4bad-8fac-a01012345670"
providers = pytest.mark.parametrize("case", CASES)
both_paths = pytest.mark.parametrize("leased", [False, True], ids=["chat", "leased"])
thinking = pytest.mark.parametrize("thinks", [False, True], ids=["plain", "thinking"])


@tool
def save_note(title: str) -> str:
    """메모를 저장합니다."""
    return f"{title} 저장함"


async def _turn(
    model: Any,
    question: str,
    *,
    policy: GatePolicy | None,
    store: InMemorySaver,
    thread: str,
    keeps_original: bool = False,
) -> tuple[str, list[Any]]:
    run = str(uuid4())
    config = {"configurable": {"thread_id": thread, "moldy_run_id": run}}
    errors: list[Any] = []
    if policy is None or keeps_original:
        with chat_model_build(policy):
            graph = build_agent(model, [save_note], "System", checkpointer=store)
    else:
        saver = ProtectedCheckpointSaver(store, policy, thread_id=thread, run_id=run)
        with chat_model_build(policy):
            graph = build_agent(model, [save_note], "System", checkpointer=saver)
        saver.bind_graph(graph)
    graph = graph.bind(durability="sync")
    frames = stream_agent_response_langgraph(
        graph,
        [HumanMessage(question, id=str(new_model_call_id()))],
        config,
        run_id=run,
        error_sink=errors,
        output_policy=policy,
    )
    sent = "".join([frame async for frame in frames])
    if errors:
        raise errors[0].error
    return sent, (await graph.aget_state(config)).values["messages"]


async def _chat(
    case: str,
    wire: GeminiWire | ResponsesWire,
    monkeypatch: pytest.MonkeyPatch,
    *,
    leased: bool = False,
) -> tuple[str, list[Any]]:
    with answered_by(monkeypatch, wire):
        async with model_for(leased, wire.provider, None, CASES[case][1]) as model:
            return await _turn(
                connect(model, wire),
                "봄 행사 메모를 저장해 주세요.",
                policy=GatePolicy(uuid4(), "enforce", surface="web_chat"),
                store=InMemorySaver(),
                thread=str(uuid4()),
            )


@providers
@both_paths
@thinking
async def test_the_model_answers(
    case: str, leased: bool, thinks: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind = CASES[case][0]
    wire = kind([*[kind.thought()] * thinks, kind.text("저장할 내용을 알려 주세요.")])

    sent, messages = await _chat(case, wire, monkeypatch, leased=leased)

    assert "저장할 내용을 알려 주세요." in json.dumps(sent, ensure_ascii=False)
    assert messages[-1].content == "저장할 내용을 알려 주세요."
    assert SIGNATURE not in sent + repr(messages)


@providers
@both_paths
@thinking
async def test_the_model_uses_a_tool_and_answers_with_its_result(
    case: str, leased: bool, thinks: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind = CASES[case][0]
    call = kind.call("save_note", {"title": "봄 행사"})
    thoughts = [kind.thought()] * thinks
    wire = kind(
        [*thoughts, kind.text("저장하겠습니다."), call], [*thoughts, kind.text("저장했습니다.")]
    )

    sent, messages = await _chat(case, wire, monkeypatch, leased=leased)

    assert [m.content for m in messages[-3:]] == [
        "저장하겠습니다.",
        "봄 행사 저장함",
        "저장했습니다.",
    ]
    assert SIGNATURE not in sent + repr(messages)


@providers
@both_paths
async def test_two_calls_in_one_answer_go_back_to_the_model(
    case: str, leased: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind = CASES[case][0]
    calls = [kind.call("save_note", {"title": t}, f"call_{t}") for t in ("spring", "autumn")]
    wire = kind([kind.thought(), *calls], [kind.text("저장했습니다.")])

    _, messages = await _chat(case, wire, monkeypatch, leased=leased)

    assert [m.content for m in messages if m.type == "tool"] == ["spring 저장함", "autumn 저장함"]
    replayed = json.dumps(wire.requests[1], ensure_ascii=False)
    assert replayed.count("spring 저장함") == replayed.count("autumn 저장함") == 1


@both_paths
async def test_an_answer_whose_id_looks_like_private_data_gets_another(
    leased: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = ResponsesWire([ResponsesWire.text("끝났습니다.")], ident=PHONE_RESPONSE)

    sent, messages = await _chat("responses", wire, monkeypatch, leased=leased)

    assert messages[-1].content == "끝났습니다."
    assert messages[-1].id.startswith("lc_run--")
    assert PHONE_RESPONSE not in sent + repr(messages)


@pytest.mark.parametrize("case", [*CLAUDE, *CASES])
@pytest.mark.parametrize("streamed", [True, False], ids=["streamed", "whole"])
@pytest.mark.parametrize("keeps_original", [False, True], ids=["checked-copy", "original"])
async def test_a_chat_goes_on_after_its_protection_is_turned_on(
    case: str, streamed: bool, keeps_original: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The saved answers still have the thinking and the copied calls of their provider."""
    if case in CLAUDE:
        kind: Any = AnthropicWire
        thought, say, call, name = CLAUDE[case], text, tool_use, "claude-sonnet-5-5"
    else:
        kind, name = CASES[case]
        thought, say, call = kind.thought(), kind.text, kind.call
    wire = kind(
        [thought, say("저장하겠습니다."), call("save_note", {"title": "봄"}, "call_spring")],
        [thought, call("save_note", {"title": "여름"}, "call_summer")],
        [thought],
        [thought, say("천만에요.")],
        [thought, say("네.")],
    )
    if case in CLAUDE:
        answered = direct_claude(monkeypatch, wire)
        connection = ("anthropic", "https://api.example.test", name)
    else:
        answered, connection = answered_by(monkeypatch, wire), (wire.provider, None, name)
    chat: dict[str, Any] = {"store": InMemorySaver(), "thread": str(uuid4())}
    protected = {
        "policy": GatePolicy(uuid4(), "enforce", surface="web_chat"),
        "keeps_original": keeps_original,
    }
    with answered:
        async with model_for(False, *connection) as model:
            if case not in CLAUDE:
                connect(model, wire)
            if streamed:
                _, saved = await _turn(model, "메모를 저장해 주세요.", policy=None, **chat)
            else:
                graph = build_agent(model, [save_note], "System", checkpointer=chat["store"])
                asked = HumanMessage("메모를 저장해 주세요.", id=str(new_model_call_id()))
                config: Any = {"configurable": {"thread_id": chat["thread"]}}
                answer = await graph.ainvoke({"messages": [asked]}, config, durability="sync")
                saved = answer["messages"]
            assert all(isinstance(saved[at].content, list) for at in (1, 3, 5))
            sent, _ = await _turn(model, "고마워요.", **protected, **chat)
            more, messages = await _turn(model, "이어서 해 주세요.", **protected, **chat)

    assert [m.text for m in messages[1:]] == [
        "저장하겠습니다.",
        "봄 저장함",
        "",
        "여름 저장함",
        "",
        "고마워요.",
        "천만에요.",
        "이어서 해 주세요.",
        "네.",
    ]
    asked_later = json.dumps(wire.requests[3:], ensure_ascii=False)
    assert "저장하겠습니다." in asked_later and "여름 저장함" in asked_later
    written = [m for m in messages if not keeps_original or m.id not in {one.id for one in saved}]
    for private in (THOUGHT, SIGNATURE, CLAUDE_SIGNATURE):
        assert private not in sent + more + asked_later + repr(written)


async def test_a_chat_goes_on_when_a_saved_id_looks_like_a_phone_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, thread = InMemorySaver(), str(uuid4())
    wire = GeminiWire([GeminiWire.text("천만에요.")])
    call = {"id": PHONE_CALL, "name": "save_note", "args": {"title": "봄"}}
    with answered_by(monkeypatch, wire):
        async with model_for(False, "google", None, "gemini-3-pro-preview") as model:
            connect(model, wire)
            await build_agent(model, [save_note], "System", checkpointer=store).aupdate_state(
                {"configurable": {"thread_id": thread}},
                {
                    "messages": [
                        HumanMessage("저장해 주세요.", id=str(new_model_call_id())),
                        AIMessage("", id=PHONE_AI, tool_calls=[call]),
                        ToolMessage(
                            "봄 저장함", id=PHONE_TOOL, tool_call_id=PHONE_CALL, name="save_note"
                        ),
                        HumanMessage(
                            "제목도 알려 주세요.",
                            id=steer_message_id(new_web_steer_id()),
                            response_metadata={
                                STEER_INPUT_MARKER: True,
                                STEER_POSITION: {"message_id": PHONE_TOOL, "offset": 0},
                            },
                        ),
                        AIMessage("저장했습니다.", id=f"{PHONE_AI}-0"),
                    ]
                },
                as_node="model",
            )
            _, messages = await _turn(
                model,
                "고마워요.",
                policy=GatePolicy(uuid4(), "enforce", surface="web_chat"),
                store=store,
                thread=thread,
            )

    assert messages[1].tool_calls[0]["id"] == messages[2].tool_call_id == PHONE_CALL
    assert [m.id for m in (*messages[1:3], messages[4])] == [
        PHONE_AI,
        PHONE_TOOL,
        f"{PHONE_AI}-0",
    ]
    assert messages[-1].content == "천만에요."
