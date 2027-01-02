"""Texts that only the model reads stand in front of the question they were first sent with."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

from app.agent_runtime.runtime.goal_run import GoalRunMiddleware
from app.agent_runtime.runtime.memory_recall_middleware import MemoryRecallMiddleware
from app.agent_runtime.runtime.middleware_slots import root_input_stack
from app.agent_runtime.runtime.placed_context import (
    PlacedRecall,
    RootContextMiddleware,
    has_answer,
)
from app.agent_runtime.runtime.root_context import (
    RegenerationNoteMiddleware,
    RoomInstructionMiddleware,
)
from app.schemas.conversation_graph_input import STEER_INPUT_MARKER

FIRST = HumanMessage("첫 질문", id="q1")
SECOND = HumanMessage("둘째 질문", id="q2")
THIRD = HumanMessage("셋째 질문", id="q3")
ANSWER = AIMessage("답변", id="a1")
SUMMARY = HumanMessage("요약", id="s1", additional_kwargs={"lc_source": "summarization"})


def _sent(
    middleware: RootContextMiddleware,
    *messages: AnyMessage,
    branch: Sequence[AnyMessage] = (),
) -> list[str]:
    request = ModelRequest(
        model=FakeListChatModel(responses=["x"]),
        messages=list(messages),
        state={"messages": list(branch or messages)},
    )
    return [
        str(message.content)
        for message in middleware.wrap_model_call(request, lambda sent: sent).messages
        if isinstance(message, HumanMessage)
    ]


def _recall(question: str | None, *memories: int) -> PlacedRecall:
    lines = tuple((UUID(int=memory), f"- 기억 {memory}") for memory in memories)
    return PlacedRecall(question, f"2026-12-0{min(memories)}", lines)


def _recalled(day: int, *memories: int) -> str:
    lines = [f"- 기억 {memory}" for memory in memories]
    return "\n".join([f'<recalled_memories date="2026-12-0{day}">', *lines, "</recalled_memories>"])


def test_what_is_added_while_a_run_works_does_not_move_the_text() -> None:
    note = RegenerationNoteMiddleware("안내")
    added = HumanMessage("표로", id="s", response_metadata={STEER_INPUT_MARKER: {"seq": 1}})

    assert _sent(note, FIRST) == ["안내", "첫 질문"]
    assert _sent(note, FIRST, ANSWER, added) == ["안내", "첫 질문", "표로"]
    assert _sent(RegenerationNoteMiddleware("안내"), FIRST, ANSWER, added) == [
        "안내",
        "첫 질문",
        "표로",
    ]


def test_the_note_leaves_with_its_question() -> None:
    note = RegenerationNoteMiddleware("안내")

    assert _sent(note, FIRST, ANSWER, SECOND) == ["첫 질문", "안내", "둘째 질문"]
    assert _sent(note, SUMMARY, branch=[FIRST, ANSWER, SECOND]) == ["요약"]


def test_what_was_added_waits_alone_only_after_the_question_had_its_answer() -> None:
    added = HumanMessage("표로", id="s", response_metadata={STEER_INPUT_MARKER: {"seq": 1}})
    call = AIMessage("볼게요", tool_calls=[{"name": "find", "args": {}, "id": "c1"}])
    found = ToolMessage("자료", tool_call_id="c1")

    assert has_answer([FIRST, ANSWER, added])
    assert has_answer([FIRST, ANSWER, added, call, found])
    assert not has_answer([FIRST, call, found, added])
    assert not has_answer([FIRST, AIMessage([{"type": "thinking", "thinking": "음"}]), added])
    assert not has_answer([FIRST, ANSWER, SECOND])


def test_a_text_is_told_again_only_after_it_changed() -> None:
    told = [("q1", "지침 1")]

    assert _sent(RoomInstructionMiddleware("지침 1", told), FIRST, ANSWER, SECOND) == [
        "지침 1",
        "첫 질문",
        "둘째 질문",
    ]
    assert _sent(RoomInstructionMiddleware("지침 2", told), FIRST, ANSWER, SECOND) == [
        "지침 1",
        "첫 질문",
        "지침 2",
        "둘째 질문",
    ]


def test_a_text_of_a_question_on_another_branch_is_left_out() -> None:
    edited = HumanMessage("고친 질문", id="q2b")

    assert _sent(RoomInstructionMiddleware("지침", [("q2", "지침")]), FIRST, ANSWER, edited) == [
        "첫 질문",
        "지침",
        "고친 질문",
    ]


def test_of_the_summarized_questions_only_the_last_keeps_its_text() -> None:
    recalls = [_recall("q1", 1), _recall("q2", 2), _recall("q3", 3)]

    sent = _sent(
        MemoryRecallMiddleware(recalls),
        SUMMARY,
        THIRD,
        branch=[FIRST, ANSWER, SECOND, ANSWER, THIRD],
    )

    assert sent == ["요약", _recalled(2, 2), _recalled(3, 3), "셋째 질문"]


def test_a_summary_in_the_middle_of_a_run_keeps_the_text_of_its_question() -> None:
    recall = MemoryRecallMiddleware([_recall(None, 1)])
    _sent(recall, FIRST)

    assert _sent(recall, SUMMARY, ANSWER, branch=[FIRST, ANSWER]) == ["요약", _recalled(1, 1)]


def test_a_memory_is_shown_once_where_it_came_first() -> None:
    recalls = [_recall("q1", 1, 2), _recall("q2", 2, 3), _recall("q3", 1, 3)]
    branch = [FIRST, ANSWER, SECOND, ANSWER, THIRD]

    assert _sent(MemoryRecallMiddleware(recalls), *branch) == [
        _recalled(1, 1, 2),
        "첫 질문",
        _recalled(2, 3),
        "둘째 질문",
        "셋째 질문",
    ]


def test_a_question_that_is_answered_again_keeps_its_first_recall() -> None:
    recalls = [_recall("q1", 1), _recall(None, 2)]

    assert _sent(MemoryRecallMiddleware(recalls), FIRST) == [_recalled(1, 1), "첫 질문"]


def test_the_question_comes_last_after_the_goal_the_room_the_recall_and_the_note() -> None:
    stack = root_input_stack(
        regeneration=[RegenerationNoteMiddleware("안내")],
        memory_recall=[MemoryRecallMiddleware([_recall(None, 1)])],
        room_instructions=[RoomInstructionMiddleware("지침")],
        prepared_goal=[GoalRunMiddleware("c", "목표", automatic=False, read_tools=[])],
    )
    request: Any = ModelRequest(model=FakeListChatModel(responses=["x"]), messages=[FIRST])

    def keep(sent: Any) -> Any:
        return sent

    for middleware in stack:
        request = middleware.wrap_model_call(request, keep)

    assert [message.content for message in request.messages] == [
        "목표",
        "지침",
        _recalled(1, 1),
        "안내",
        "첫 질문",
    ]


async def test_a_question_that_could_not_be_recorded_is_still_answered() -> None:
    asked = []

    async def refused(question: str) -> None:
        asked.append(question)
        raise ConnectionError

    async def model(request: ModelRequest) -> list[str]:
        return [str(message.content) for message in request.messages]

    middleware = RoomInstructionMiddleware("지침", (), refused)
    request = ModelRequest(model=FakeListChatModel(responses=["x"]), messages=[FIRST])

    for _ in range(2):
        assert await middleware.awrap_model_call(request, model) == ["지침", "첫 질문"]
    assert asked == ["q1"]
