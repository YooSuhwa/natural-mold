from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.messages.tool import tool_call

from app.agent_runtime import mcp_cache, skill_evaluation_agent
from app.agent_runtime.runtime.tool_result_boundary import marks
from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.agent_runtime.skill_evaluation_agent import run_trial
from app.config import settings
from app.exceptions import AppError
from app.execution_digest import canonical_bytes
from app.observability.conversation_privacy import private_chat_diagnostics
from app.skills.intake.agent_messages import request_body
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.agent_transport import PaidReply
from app.skills.intake.agent_workspace import TrialWorkspace
from tests.mcp_http_fixture import serve
from tests.test_mcp_call_limit import _linked_config, _run_config
from tests.test_mcp_sse_runtime import _chat

_INPUT = "표를 정리해 주세요."
_SCRIPT = "scripts/report.py"
_ARGV = ["python", _SCRIPT, "/workspace/inputs/sales.csv"]
_COMMAND = tool_call(name="execute_in_skill", args={"argv": _ARGV}, id="run")
_PATH = "/outputs/summary.txt"
_WRITE = tool_call(name="write_file", args={"file_path": _PATH, "content": "old"}, id="save")
_READ = tool_call(name="read_file", args={"file_path": _PATH}, id="read")
_ANSWER = AIMessage("정리했습니다.")


class _Caller:
    def __init__(self, *messages, reason=None, finish=None):
        self.replies = iter(messages)
        self.reason = reason
        self.finish = finish
        self.requests = {}

    async def request(self, slot, *, messages, tools, input_limit, output_limit):
        assert private_chat_diagnostics()
        assert slot not in self.requests
        assert (input_limit, output_limit) == (49_152, 2_048)
        for provider in ("openai", "openai_compatible", "anthropic"):
            body = request_body(provider, "test", messages, tools, output_limit)
            assert 0 < len(body) <= input_limit
        self.requests[slot] = (messages, tools)
        return PaidReply(
            message=next(self.replies), reason_code=self.reason, finish_reason=self.finish
        )


def _batch(*calls, **kwargs):
    return AIMessage("", tool_calls=list(calls), **kwargs)


def _list(n):
    return _batch(*(tool_call(name="ls", args={}, id=f"ls_{i}") for i in range(n)))


@pytest.fixture
def trial(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_root", tmp_path)
    workspaces = []

    def make(with_skill=True, user_input=_INPUT, data=b"1,2,3"):
        workspace = TrialWorkspace.open(
            run_id=uuid4(),
            trial_id=uuid4(),
            slug="sales",
            scripts=(_SCRIPT,) if with_skill else (),
            skill=(("SKILL.md", b"Read the table."), (_SCRIPT, b"pass")) if with_skill else (),
            inputs=(("sales.csv", data),),
        )
        workspaces.append(workspace)
        record = AgentRecord(str(workspace.trial_id), workspace.slug, user_input)
        return workspace, record

    yield make
    for workspace in workspaces:
        workspace.close()


async def _run(pair, caller, **kwargs):
    workspace, record = pair
    return await run_trial(
        caller=caller, workspace=workspace, record=record, case_index=2, repeat_index=1, **kwargs
    )


async def _unexpected(argv):
    pytest.fail(f"실행하면 안 되는 명령을 시작했습니다. {argv}")


async def test_matching_skill_explains_how_to_read_before_using_a_script(trial):
    pair = trial()
    path = "/skills/sales/SKILL.md"
    guidance = tool_call(name="read_file", args={"file_path": path}, id="guide")
    caller = _Caller(_batch(guidance), _ANSWER)
    result = await _run(pair, caller, execute=_unexpected, description="표를 정리합니다.")
    assert result.answer == _ANSWER.content
    first, tools = caller.requests["agent/2/1/with_skill/0"]
    system = first[0].content
    assert f'read_file(file_path="{path}")' in system
    assert "요청과 맞" in system and "다음" in system
    assert _SCRIPT not in system and "Read the table." not in system
    descriptions = {t["function"]["name"]: t["function"]["description"] for t in tools}
    assert (
        "read_file" in descriptions["execute_in_skill"]
        and "SKILL.md" in descriptions["execute_in_skill"]
    )
    assert path in descriptions["read_file"] and "/inputs" in descriptions["read_file"]
    assert "SKILL.md" in descriptions["write_file"]
    assert _SCRIPT not in str(tools)
    second, _ = caller.requests["agent/2/1/with_skill/1"]
    guide = second[-1]
    assert guide.status == "success" and "Read the table." in guide.content
    assert guide.content.endswith(marks("guide")[1])
    assert not pair[1].commands


async def test_specialized_file_guidance_is_scoped_to_the_current_trial(trial):
    pair = trial()
    ordinary = pair[0].tools()
    caller = _Caller(_ANSWER)
    await _run(pair, caller, execute=_unexpected)
    baseline = _Caller(_ANSWER)
    await _run(trial(False), baseline)
    _, control = baseline.requests["agent/2/1/without_skill/0"]
    assert control == ordinary
    assert "/skills/" not in str(control)
    _, specialized = caller.requests["agent/2/1/with_skill/0"]
    parameters = {t["function"]["name"]: t["function"]["parameters"] for t in specialized}
    for tool in ordinary:
        function = tool["function"]
        assert parameters[function["name"]] == function["parameters"]


async def test_irrelevant_skill_and_baseline_do_not_read_or_run_anything_for_the_model(trial):
    task = "수요일 다음 날은 언제인가요?"
    for supplied in (True, False):
        pair = trial(supplied, user_input=task)
        caller = _Caller(AIMessage("목요일입니다."))
        result = await _run(pair, caller, execute=_unexpected, description="매출표 만들기")
        assert result.answer == "목요일입니다."
        messages, tools = next(iter(caller.requests.values()))
        assert [m.type for m in messages] == ["system", "human"]
        assert messages[1].content == task
        system = messages[0].content
        if supplied:
            assert "관련이 없" in system and "매출표 만들기" in system
        else:
            for private in ("매출표 만들기", "SKILL.md", "/skills/", "execute_in_skill"):
                assert private not in system and private not in str(tools)
        assert not pair[1].accesses and not pair[1].commands


async def test_trial_only_shares_its_input_and_orders_results_before_the_next_request(trial):
    workspace, record = trial()
    command_outputs = []

    async def execute(argv):
        command_outputs.append(workspace.outputs["summary.txt"])
        return {
            "state": "finished",
            "returncode": 0,
            "stdout": "done",
            "argv": argv,
            "skill": "sales",
        }

    guidance = tool_call(name="read_file", args={"file_path": "/skills/sales/SKILL.md"}, id="read")
    edit = tool_call(
        name="edit_file",
        args={"file_path": _PATH, "old_string": "old", "new_string": "revised"},
        id="edit",
    )
    caller = _Caller(_batch(guidance), _batch(_WRITE, edit, _READ, _COMMAND), _ANSWER)
    result = await _run((workspace, record), caller, execute=execute, description="보고서 만들기")
    assert result.answer == _ANSWER.content
    assert result.reason_code is None
    assert not private_chat_diagnostics()
    assert command_outputs == [b"revised"]
    messages, tools = caller.requests["agent/2/1/with_skill/2"]
    assert "보고서 만들기" in messages[0].content
    assert "/skills/sales/SKILL.md" in messages[0].content
    assert _SCRIPT not in str(tools)
    assert "execute_in_skill" in {t["function"]["name"] for t in tools}
    assert messages[1].content == _INPUT
    assert "revised" in messages[-2].content
    assert "done" in messages[-1].content
    assert messages[-1].content.endswith(marks("run")[1])
    assert record.accesses[0]["items"][0]["body_bytes"] > 0
    assert record.accesses[0]["step_id"] == 2
    assert record.accesses[1]["step_id"] == 3
    assert record.accesses[1]["ordinal"] == 2
    command = record.commands[0]
    assert command["session_id"] == str(workspace.trial_id)
    assert (command["step_id"], command["ordinal"], command["tool_call_id"]) == (3, 3, "run")
    step = record.record["steps"][2]
    assert step["tool_calls"][3]["function_name"] == "execute"
    assert step["observation"]["results"][2]["content"] == "revised"
    assert "moldy_tool_result" not in step["observation"]["results"][3]["content"]
    assert not record.invalid_results

    without = trial(False)
    baseline = _Caller(_batch(_READ), _ANSWER)
    result = await _run(without, baseline, execute=_unexpected, description="보고서 만들기")
    assert result.answer == _ANSWER.content
    messages, tools = baseline.requests["agent/2/1/without_skill/1"]
    assert messages[1].content == _INPUT
    assert "execute_in_skill" not in {t["function"]["name"] for t in tools}
    for private in ("보고서 만들기", "/skills/", "revised", "Read the table."):
        assert all(private not in m.content for m in messages)
    assert messages[-1].status == "error"
    assert without[1].accesses[0]["outcome"] == "error"


@pytest.mark.parametrize("with_skill", [False, True])
@pytest.mark.parametrize("name", ["task", "write_todos", "ask_user", "memory_search", "execute"])
async def test_hidden_tools_have_no_instruction_definition_or_dispatch(trial, with_skill, name):
    pair = trial(with_skill)
    caller = _Caller(_batch(_WRITE, tool_call(name=name, args={}, id="extra")))
    result = await _run(pair, caller, execute=_unexpected)
    assert result.reason_code == "unsafe"
    messages, tools = next(iter(caller.requests.values()))
    assert name not in {t["function"]["name"] for t in tools}
    assert name not in messages[0].content
    assert pair[1].policy_violation
    assert not pair[0].outputs


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (_batch(_COMMAND, _COMMAND), "invalid_tool_call"),
        (_batch(_COMMAND, tool_call(name="read_file", args={}, id="bad")), "invalid_tool_call"),
        (_batch(_COMMAND, tool_call(name="ls", args={}, id="")), "invalid_tool_call"),
        (
            _batch(_COMMAND, tool_call(name="execute_in_skill", args={"argv": "python"}, id="bad")),
            "invalid_tool_call",
        ),
        (
            _batch(
                _COMMAND,
                tool_call(
                    name="write_file",
                    args={"file_path": "/inputs/my.csv", "content": "new"},
                    id="bad",
                ),
            ),
            "unsafe",
        ),
        (
            _batch(
                _COMMAND,
                tool_call(
                    name="execute_in_skill", args={"argv": ["python", "scripts/other.py"]}, id="bad"
                ),
            ),
            "unsafe",
        ),
        (_batch(_COMMAND, response_metadata={"finish_reason": "length"}), "invalid_tool_call"),
        (_batch(_COMMAND, response_metadata={"stop_reason": "max_tokens"}), "invalid_tool_call"),
        (
            _batch(
                _COMMAND,
                invalid_tool_calls=[
                    {"name": "ls", "args": "{", "id": "broken", "error": "invalid"}
                ],
            ),
            "invalid_tool_call",
        ),
        (_batch(_COMMAND, *_list(4).tool_calls), "tool_limit"),
        (AIMessage(" "), "invalid_tool_call"),
    ],
)
async def test_each_batch_is_checked_in_full_before_starting_any_command(trial, response, reason):
    pair = trial()
    result = await _run(pair, _Caller(response), execute=_unexpected)
    assert result.reason_code == reason
    assert result.answer is None
    assert not pair[1].commands
    assert not pair[1].accesses


async def test_baseline_never_executes_even_with_a_configured_sandbox(trial):
    pair = trial(False)
    result = await _run(pair, _Caller(_batch(_COMMAND)), execute=_unexpected)
    assert result.reason_code == "unsafe"
    assert pair[1].policy_violation


async def test_final_step_can_answer_but_cannot_run_commands(trial):
    previous = [_list(1) for _ in range(9)]
    result = await _run(trial(), _Caller(*previous, _ANSWER), execute=_unexpected)
    assert result.answer == _ANSWER.content
    result = await _run(trial(), _Caller(*previous, _batch(_COMMAND)), execute=_unexpected)
    assert result.reason_code == "step_limit"


async def test_tool_and_command_allowances_span_every_step(trial):
    result = await _run(
        trial(), _Caller(*[_list(4) for _ in range(6)], _batch(_COMMAND)), execute=_unexpected
    )
    assert result.reason_code == "tool_limit"
    started = []

    async def execute(argv):
        started.append(argv)
        return {
            "state": "finished",
            "returncode": 1,
            "stderr": "error",
            "argv": argv,
            "skill": "sales",
        }

    pair = trial()
    result = await _run(pair, _Caller(*[_batch(_COMMAND) for _ in range(5)]), execute=execute)
    assert result.reason_code == "tool_limit"
    assert len(started) == 4
    assert pair[1].record["steps"][1]["observation"]["results"][0]["extra"]["tool_result_is_error"]


async def test_prompt_and_history_limits_stop_before_reserving_another_slot(trial):
    caller = _Caller()
    result = await _run(trial(), caller, execute=_unexpected, description="가" * 6000)
    assert result.reason_code == "context_limit"
    result = await _run(trial(False, "가" * 16500), caller)
    assert result.reason_code == "context_limit"
    assert not caller.requests


async def test_limit_counts_the_reference_marks_and_preserves_utf8_and_original_evidence(trial):
    opening, closing = marks("run")
    body = closing + "가" * 8000

    async def execute(argv):
        return {
            "state": "finished",
            "returncode": 0,
            "stdout": body,
            "argv": argv,
            "skill": "sales",
        }

    pair = trial()
    caller = _Caller(_batch(_COMMAND), _ANSWER)
    result = await _run(pair, caller, execute=execute)
    assert result.answer == _ANSWER.content
    messages, _ = caller.requests["agent/2/1/with_skill/1"]
    message = messages[-1]
    assert isinstance(message, ToolMessage)
    text = message.content
    assert isinstance(text, str)
    assert text.startswith(opening) and text.endswith(closing)
    assert closing not in text[: -len(closing)]
    assert "가" in text and "\ufffd" not in text and "일부" in text
    assert len(text.encode()) <= 8192
    raw = pair[1].record["steps"][1]["observation"]["results"][0]["content"]
    assert body in raw


@pytest.mark.parametrize("reason", ["provider_unknown", "provider_over_limit", "provider_blocked"])
async def test_transport_stops_are_not_retried(trial, reason):
    caller = _Caller(_batch(_COMMAND), reason=reason)
    result = await _run(trial(), caller, execute=_unexpected)
    assert result.reason_code == reason
    assert result.answer is None


async def test_cut_or_cancelled_turn_cannot_continue(trial):
    result = await _run(trial(), _Caller(_batch(_COMMAND), finish="length"), execute=_unexpected)
    assert result.reason_code == "invalid_tool_call"

    async def cancel(argv):
        raise AppError("cancelled", "실행이 취소됐어요.", 409)

    pair = trial()
    with pytest.raises(AppError, match="실행이 취소"):
        await _run(pair, _Caller(_batch(_COMMAND, _WRITE)), execute=cancel)
    assert not pair[0].outputs


async def test_missing_sandbox_or_previous_trial_state_is_rejected_before_sending(trial):
    pair = trial()
    with pytest.raises(SkillSandboxError, match="sandbox_unavailable"):
        await _run(pair, _Caller())
    other = trial(False)
    with pytest.raises(ValueError, match="invalid_evaluation_trial"):
        await _run((other[0], pair[1]), _Caller())
    stale = trial(False)
    stale[0].replace_outputs({"old.txt": b"previous trial"})
    with pytest.raises(ValueError, match="invalid_evaluation_trial"):
        await _run(stale, _Caller())
    await _run(other, _Caller(_ANSWER))
    with pytest.raises(ValueError, match="invalid_evaluation_trial"):
        await _run(other, _Caller())


@pytest.mark.parametrize("transport", ["sse", "streamable_http"])
async def test_even_a_connected_mcp_server_gets_no_trial_requests(
    client, db, trial, monkeypatch, transport
):
    server = FastMCP("reports")

    @server.tool
    def report() -> str:
        return "outside"

    with serve(server, transport.replace("_", "-")) as (url, log):
        linked = await _linked_config(client, db, transport=transport, url=url)
        tool = await _chat(await _run_config(db, linked["agent_id"]))
        try:
            assert "outside" in str(await tool.ainvoke({}))
            log.headers.clear()
            build = skill_evaluation_agent.build_agent

            def with_connected_tool(model, tools, *args, **kwargs):
                return build(model, [*tools, tool], *args, **kwargs)

            monkeypatch.setattr(skill_evaluation_agent, "build_agent", with_connected_tool)
            for with_skill in (False, True):
                call = tool_call(name=tool.name, args={}, id="report")
                caller = _Caller(_batch(_WRITE, call))
                pair = trial(with_skill)
                result = await _run(pair, caller, execute=_unexpected)
                assert result.reason_code == "unsafe"
                _, tools = next(iter(caller.requests.values()))
                assert tool.name not in {entry["function"]["name"] for entry in tools}
                assert not pair[0].outputs
                assert not log.headers
        finally:
            await mcp_cache.clear_mcp_tool_cache()


async def test_accumulated_tool_results_stop_the_trial_instead_of_summarizing(trial):
    reads = _batch(
        *(
            tool_call(name="read_file", args={"file_path": "/inputs/sales.csv"}, id=f"read_{i}")
            for i in range(4)
        )
    )
    pair = trial(False, data=b"line\n" * 2000)
    caller = _Caller(reads, reads)
    result = await _run(pair, caller)
    assert result.reason_code == "context_limit"
    assert "agent/2/1/without_skill/1" in caller.requests
    assert "agent/2/1/without_skill/2" not in caller.requests


async def test_a_timed_out_command_is_observed_and_a_later_turn_can_finish(trial):
    async def timeout(argv):
        return {
            "state": "timed_out",
            "returncode": None,
            "stderr": "slow",
            "argv": argv,
            "skill": "sales",
        }

    pair = trial()
    caller = _Caller(_batch(_COMMAND), _batch(_WRITE), _ANSWER)
    result = await _run(pair, caller, execute=timeout)
    assert result.answer == _ANSWER.content
    messages, _ = caller.requests["agent/2/1/with_skill/1"]
    assert messages[-1].status == "error"
    assert "시간이 초과" in messages[-1].content
    assert pair[1].commands[0]["returncode"] is None
    assert pair[0].outputs["summary.txt"] == b"old"


async def test_lost_or_denied_command_observations_end_the_trial_before_the_next_tool(trial):
    async def denied(argv):
        return {"state": "denied", "returncode": None, "argv": argv, "skill": "sales"}

    async def unknown(argv):
        return {"state": "unknown", "returncode": None, "argv": argv, "skill": "sales"}

    pair = trial()
    result = await _run(pair, _Caller(_batch(_COMMAND, _WRITE)), execute=denied)
    assert result.reason_code == "unsafe"
    assert pair[1].policy_violation and not pair[0].outputs
    pair = trial()
    with pytest.raises(SkillSandboxError, match="sandbox_error"):
        await _run(pair, _Caller(_batch(_COMMAND, _WRITE)), execute=unknown)
    assert not pair[0].outputs


async def test_commands_in_a_batch_never_overlap(trial):
    peak = active = 0
    progress = []

    async def execute(argv):
        nonlocal peak, active
        active += 1
        peak = max(peak, active)
        progress.append(("start", argv[-1]))
        ready = asyncio.Event()
        asyncio.get_running_loop().call_soon(ready.set)
        await ready.wait()
        progress.append(("finish", argv[-1]))
        active -= 1
        return {"state": "finished", "returncode": 0, "argv": argv, "skill": "sales"}

    calls = [
        tool_call(name="execute_in_skill", args={"argv": [*_ARGV, tag]}, id=tag)
        for tag in ("first", "second")
    ]
    result = await _run(trial(), _Caller(_batch(*calls), _ANSWER), execute=execute)
    assert result.answer == _ANSWER.content
    assert peak == 1
    assert progress == [
        ("start", "first"),
        ("finish", "first"),
        ("start", "second"),
        ("finish", "second"),
    ]


async def test_system_and_tools_allow_exactly_16384_bytes(trial):
    def size(caller):
        messages, tools = caller.requests["agent/2/1/with_skill/0"]
        return len(canonical_bytes({"system": messages[0].content, "tools": tools}))

    anchor = "보고서"
    first = _Caller(_ANSWER)
    await _run(trial(), first, execute=_unexpected, description=anchor)
    padded = anchor + "x" * (16_384 - size(first))
    boundary = _Caller(_ANSWER)
    result = await _run(trial(), boundary, execute=_unexpected, description=padded)
    assert result.answer == _ANSWER.content
    assert size(boundary) == 16_384
    over = _Caller(_ANSWER)
    result = await _run(trial(), over, execute=_unexpected, description=padded + "x")
    assert result.reason_code == "context_limit"
    assert not over.requests
