"""A run that repeats the same steps is told so, then stopped as failed."""

from __future__ import annotations

from typing import Any

import pytest
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.content import create_image_block, create_text_block
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.agent_runtime.moldy_refused_calls import (
    GOAL_TURN,
    GOAL_TURN_OFFLINE,
    NO_CHILD_DRAFT,
    NO_DRAFT,
    NO_PROPOSAL,
    NO_SCRIPT,
    NOT_ASKED,
    READ_ONLY,
    RESULT_TURN,
    UNAVAILABLE,
    was_refused,
)
from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.repeated_steps import (
    _REFUSED_NOTICE,
    NOTICE_AT,
    NOTICE_NAME,
    STOP_AT,
    WAITING_RESULT_MAX,
    WAITING_STOP_AT,
    RepeatedStepsError,
    RepeatedStepsGuard,
    _waits,
    latest_steps,
    repeats,
)
from tests.authz import prepared_entry_testkit as ekit
from tests.authz import prepared_materialization_testkit as kit
from tests.authz import prepared_trigger_testkit as tkit


def _call(index: int, name: str = "ls", **args: Any) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"c{index}"}])


class Scripted(GenericFakeChatModel):
    seen: list[Any] = []

    def bind_tools(self, tools: Any, **_: Any) -> Any:
        return self

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def _agent(script: list[AIMessage], result: Any = "same", saver: Any = None) -> tuple[Any, Any]:
    @tool
    def ls(path: str = "/") -> str:
        """List."""
        return str(result() if callable(result) else result)

    @tool
    def sleep(seconds: int = 1) -> str:
        """Sleep."""
        return "ok"

    model = Scripted(messages=iter(script), seen=[])
    return create_agent(
        model, [ls, sleep], middleware=[RepeatedStepsGuard()], checkpointer=saver
    ), model


def _notices(model: Any) -> list[int]:
    return [
        index
        for index, messages in enumerate(model.seen, 1)
        if any(getattr(m, "name", None) == NOTICE_NAME for m in messages)
    ]


async def test_same_call_same_result_stops_at_the_limit() -> None:
    agent, model = _agent([_call(i, path="/") for i in range(200)])
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": [HumanMessage("go")]})
    assert len(model.seen) == STOP_AT
    assert _notices(model) == list(range(NOTICE_AT + 1, STOP_AT + 1))


async def test_notice_is_not_saved_and_a_changed_call_goes_on() -> None:
    script = [_call(i, path="/") for i in range(4)] + [_call(9, path="/other"), AIMessage("done")]
    agent, model = _agent(script)
    result = await agent.ainvoke({"messages": [HumanMessage("go")]})
    assert result["messages"][-1].content == "done"
    assert _notices(model) == [4, 5]
    assert not any(getattr(m, "name", None) == NOTICE_NAME for m in result["messages"])


async def test_different_input_or_result_is_progress() -> None:
    agent, model = _agent([_call(i, path=f"/{i}") for i in range(30)] + [AIMessage("done")])
    await agent.ainvoke({"messages": [HumanMessage("go")]})
    counter = iter(range(100))
    agent, other = _agent(
        [_call(i, path="/") for i in range(30)] + [AIMessage("done")], lambda: str(next(counter))
    )
    await agent.ainvoke({"messages": [HumanMessage("go")]})
    assert _notices(model) == _notices(other) == []


@pytest.mark.parametrize(
    "result",
    [
        lambda: [create_text_block("same")],
        lambda: [
            create_text_block("chart"),
            create_image_block(base64="QQ==", mime_type="image/png"),
        ],
        lambda: "row\n" * 400,
        lambda: [create_text_block("row\n" * 400), create_image_block(url="https://a.test/1.png")],
    ],
    ids=["mcp", "mcp-image", "saved-to-a-file", "mcp-saved-to-a-file"],
)
async def test_a_new_block_id_or_file_is_not_a_new_result(result: Any) -> None:
    @tool
    def ls(path: str = "/") -> Any:
        """List."""
        return result()

    model = Scripted(messages=iter([_call(i, path="/") for i in range(200)]), seen=[])
    guards: list[Any] = [
        RepeatedStepsGuard(),
        FilesystemMiddleware(tool_token_limit_before_evict=100),
    ]
    agent = create_agent(model, [ls], middleware=guards)
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": [HumanMessage("go")]}, {"recursion_limit": 100})
    assert len(model.seen) == STOP_AT


async def test_another_picture_is_progress() -> None:
    picture = iter(range(100))

    @tool
    def ls(path: str = "/") -> Any:
        """List."""
        return [
            create_text_block("chart"),
            create_image_block(url=f"https://a.test/{next(picture)}"),
        ]

    script = [_call(i, path="/") for i in range(20)] + [AIMessage("done")]
    model = Scripted(messages=iter(script), seen=[])
    agent = create_agent(model, [ls], middleware=[RepeatedStepsGuard()])
    await agent.ainvoke({"messages": [HumanMessage("go")]}, {"recursion_limit": 100})
    assert _notices(model) == []


async def test_waiting_for_a_job_has_its_own_limit() -> None:
    script = [
        message
        for i in range(25)
        for message in (_call(2 * i, "sleep", seconds=5), _call(2 * i + 1, path="/job"))
    ]
    agent, model = _agent([*script, AIMessage("done")], '{"status": "processing"}')
    result = await agent.ainvoke({"messages": [HumanMessage("go")]}, {"recursion_limit": 500})
    assert result["messages"][-1].content == "done" and _notices(model) == []
    agent, model = _agent([_call(i, path="/job") for i in range(200)], '{"status": "processing"}')
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": [HumanMessage("go")]}, {"recursion_limit": 500})
    assert len(model.seen) == WAITING_STOP_AT


LONG = "x" * WAITING_RESULT_MAX


@pytest.mark.parametrize(
    ("name", "args", "result", "waits"),
    [
        ("ls", {}, '{"status": "running"}', True),
        ("ls", {}, "보고서를 생성 중입니다.", True),
        ("ls", {}, f"Running it again will lead to the same error. {LONG}", False),
        ("ls", {}, f'{{"order": "W1", "status": "pending", "items": "{LONG}"}}', False),
        ("wait_agent", {}, "timed out", True),
        ("queue.poll", {}, "", True),
        ("waitlist", {}, "3 people", False),
        ("execute", {"command": "sleep 30 && tail job.log"}, "no change", True),
        ("execute", {"command": "cat sleep.txt"}, "no change", False),
    ],
)
def test_what_counts_as_waiting(name: str, args: dict[str, Any], result: str, waits: bool) -> None:
    rows: list[Any] = [_call(0, name, **args), ToolMessage(result, tool_call_id="c0")]
    assert _waits(latest_steps(rows, 1)) is waits


@pytest.mark.parametrize(
    ("steps", "count"),
    [("", 1), ("a", 1), ("aaa", 3), ("ab" * 5, 9), ("abcde" * 3, 11), ("aabaac", 1)],
)
def test_how_many_steps_in_a_row_brought_nothing_new(steps: str, count: int) -> None:
    assert repeats([((name, "{}", ("1", [])),) for name in reversed(steps)]) == count


async def test_one_other_try_does_not_hide_the_repetition() -> None:
    """What a model did after the notice: one other call, then back to the first one."""
    script = [_call(i, path="/other" if i % 4 == 3 else "/") for i in range(200)]
    agent, model = _agent(script)
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": [HumanMessage("go")]}, {"recursion_limit": 500})
    assert len(model.seen) == STOP_AT + NOTICE_AT


async def test_same_answer_worded_differently_by_a_failing_tool() -> None:
    counter = iter(range(100))

    def messages(count: int) -> list[Any]:
        rows: list[Any] = [HumanMessage("go")]
        for i in range(count):
            rows += [
                _call(i, path="/"),
                ToolMessage(
                    f"request {next(counter)} failed", tool_call_id=f"c{i}", status="error"
                ),
            ]
        return rows

    agent, model = _agent([AIMessage("done")])
    await agent.ainvoke({"messages": messages(STOP_AT - 1)})
    assert _notices(model) == [1]
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": messages(STOP_AT)})


def _answered(*steps: list[tuple[str, dict[str, Any], str]]) -> list[Any]:
    """A turn of steps whose calls all failed, each with its answer."""
    rows: list[Any] = [HumanMessage("go")]
    for number, step in enumerate(steps):
        ids = [f"c{number}-{at}" for at in range(len(step))]
        calls = [
            {"name": name, "args": args, "id": i}
            for i, (name, args, _) in zip(ids, step, strict=True)
        ]
        rows.append(AIMessage("", tool_calls=calls))
        rows += [
            ToolMessage(said, tool_call_id=i, status="error")
            for i, (*_, said) in zip(ids, step, strict=True)
        ]
    return rows


REFUSALS = {
    "another input": [[("read_file", {"path": f"/{n}"}, RESULT_TURN)] for n in range(STOP_AT)],
    "another tool": [
        [("wait_agent" if n % 2 else "ls", {"n": n}, NO_DRAFT if n % 3 else NO_PROPOSAL)]
        for n in range(STOP_AT)
    ],
    "several at once": [
        [("ls", {"n": n}, RESULT_TURN), ("glob", {"n": n}, RESULT_TURN)][: 1 + n % 2]
        for n in range(STOP_AT)
    ],
}


@pytest.mark.parametrize(
    "reason",
    [
        READ_ONLY,
        RESULT_TURN,
        NO_PROPOSAL,
        NO_DRAFT,
        NO_CHILD_DRAFT,
        NOT_ASKED,
        UNAVAILABLE,
        NO_SCRIPT,
        GOAL_TURN,
        GOAL_TURN_OFFLINE,
    ],
)
def test_a_refusal_is_told_by_its_failure_and_its_words(reason: str) -> None:
    assert was_refused(ToolMessage(reason, tool_call_id="c", status="error"))
    assert not was_refused(ToolMessage(reason, tool_call_id="c"))


RAN: tuple[str, dict[str, Any], str] = ("ls", {"path": "/"}, "The folder does not exist.")


@pytest.mark.parametrize(
    ("steps", "refused"),
    [("rrrrrarrr", True), ("aaaa", False), ("araara", False), ("rarrar", False), ("arar", False)],
)
async def test_the_notice_fits_the_steps_that_repeat(steps: str, refused: bool) -> None:
    """``r`` is a refused step and ``a`` one that ran."""
    agent, model = _agent([AIMessage("done")])
    turn: list[list[tuple[str, dict[str, Any], str]]] = [
        [RAN if step == "a" else ("glob", {"n": n}, RESULT_TURN)] for n, step in enumerate(steps)
    ]
    await agent.ainvoke({"messages": _answered(*turn)})
    [sent] = model.seen
    assert sent[-1].name == NOTICE_NAME
    assert (sent[-1].text == _REFUSED_NOTICE) is refused


async def test_waiting_once_before_the_repetition_does_not_raise_the_limit() -> None:
    waited = [("wait_agent", {}, "timed out")]
    refused: list[Any] = [[("glob", {"n": n}, RESULT_TURN)] for n in range(STOP_AT)]
    agent, _ = _agent([AIMessage("done")])
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": _answered(refused[0], waited, *refused[1:])})


@pytest.mark.parametrize("steps", REFUSALS.values(), ids=REFUSALS)
async def test_calls_that_are_all_refused_repeat_whatever_they_ask_for(steps: list[Any]) -> None:
    agent, model = _agent([AIMessage("done")])
    await agent.ainvoke({"messages": _answered(*steps[1:])})
    [sent] = model.seen
    assert (sent[-1].name, sent[-1].text) == (NOTICE_NAME, _REFUSED_NOTICE)
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": _answered(*steps)})


@pytest.mark.parametrize(
    "said",
    ["The file does not exist.", RESULT_TURN.replace("작업", "일"), "[1] " + RESULT_TURN],
    ids=["failed", "similar words", "quoted"],
)
@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside refused ones"])
async def test_calls_that_ran_with_another_input_are_progress(said: str, beside: bool) -> None:
    refused = [("write_file", {}, RESULT_TURN)] if beside else []
    steps = [
        [*refused, ("read_file", {"path": f"/{n}"}, said), *refused] for n in range(3 * STOP_AT)
    ]
    agent, model = _agent([AIMessage("done")])
    await agent.ainvoke({"messages": _answered(*steps)})
    assert _notices(model) == []


async def test_a_new_message_starts_the_count_again_and_a_restart_does_not() -> None:
    """The second agent stands for another process: only the saved steps can stop it."""
    saver = InMemorySaver()
    config = {"configurable": {"thread_id": "t"}}
    agent, _ = _agent([_call(i, path="/") for i in range(50)], saver=saver)
    with pytest.raises(RepeatedStepsError):
        await agent.ainvoke({"messages": [HumanMessage("go")]}, config)
    again, model = _agent([AIMessage("never")], saver=saver)
    with pytest.raises(RepeatedStepsError):
        await again.ainvoke(None, config)
    assert model.seen == []
    after, model = _agent([AIMessage("다른 방법으로 했어요")], saver=saver)
    result = await after.ainvoke({"messages": [HumanMessage("다른 방법으로")]}, config)
    assert result["messages"][-1].content == "다른 방법으로 했어요"


async def test_chat_run_fails_with_its_own_code(db, tmp_path, monkeypatch) -> None:
    script = [_call(i, path="/") for i in range(200)] + [AIMessage("끝")]
    harness = await ekit.setup(db, tmp_path, monkeypatch, script, with_child=False)
    row = await ekit.run_through_worker(
        harness,
        harness.seeded.run_id,
        await ekit.entry_cfg(harness),
        {"messages": [{"role": "user", "content": "hi"}]},
        execute_agent_stream_langgraph,
    )
    assert (row.status, row.error_code, len(kit.SENDS)) == ("failed", "repeated_steps", STOP_AT)


async def test_a_schedule_that_repeats_an_mcp_tool_fails(db, tmp_path, monkeypatch) -> None:
    seeded = await tkit.seed_trigger(db)
    script = [tkit.mcp_call(f"c{i}") for i in range(200)]
    tkit.install(monkeypatch, tmp_path, seeded, {seeded.root_model: script})
    await tkit.execute(seeded)
    [run] = await tkit.trigger_runs(seeded)
    assert (run.status, run.error_message, len(kit.SENDS)) == ("failed", "repeated_steps", STOP_AT)


def test_code_survives_a_protected_run() -> None:
    from app.agent_runtime.run_error_codes import protected_stream_error

    error = protected_stream_error(RepeatedStepsError())
    assert run_error_code(error, "stream_error") == "repeated_steps"
