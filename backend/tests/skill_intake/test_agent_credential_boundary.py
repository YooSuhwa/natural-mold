import json

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.tool import tool_call

from app.agent_runtime.run_secrets import (
    add_run_secrets,
    get_run_secrets,
    reset_run_secrets,
    set_run_secrets,
)
from app.exceptions import AppError
from app.skills.intake import agent_plan
from app.skills.intake.agent_grade import grade_goal, grading_messages
from app.skills.intake.agent_messages import request_body
from app.skills.intake.evaluation_routes import LIMITS
from app.skills.intake.evaluation_secrets import contains_credential
from tests.skill_intake.test_agent_caller import GRADE, SECOND, SLOT, provider_reply
from tests.skill_intake.test_agent_caller import request as ask
from tests.skill_intake.test_agent_grade import GOOD
from tests.skill_intake.test_agent_payments import PRICE, finalize, hold, spent
from tests.skill_intake.test_agent_payments import funded as funded


@pytest.mark.parametrize("funded", ["direct", "gateway"], indirect=True)
@pytest.mark.parametrize("source", ["answer", "filename", "tool_result"])
async def test_known_runner_credential_never_leaves_in_the_next_request(db, funded, source, caplog):
    caller = funded.caller
    assert (await ask(caller)).cost_usd == PRICE
    key = "synthetic-example-runner"
    assert key in caller.secrets
    funded.responses.append(provider_reply(json.dumps(GOOD)))
    if source == "tool_result":
        slot = SECOND
        call = tool_call(name="read_file", args={"file_path": "/outputs/report.txt"}, id="read")
        messages = [
            SystemMessage("규칙"),
            HumanMessage("보고서를 요약하세요."),
            AIMessage("", tool_calls=[call]),
            ToolMessage("결과 " + key, tool_call_id="read"),
        ]
        incoming, outgoing = LIMITS["agent"]
        reply = await caller.request(
            slot, messages=messages, tools=[], input_limit=incoming, output_limit=outgoing
        )
        reason = reply.reason_code
    else:
        slot = GRADE
        if source == "filename":
            caller.workspace.replace_outputs({f"report-{key}.txt": b"30"})
        _, reason = await grade_goal(
            caller,
            case=funded.case,
            answer="30 " + key if source == "answer" else "30",
            case_index=0,
            repeat_index=0,
            arm="with_skill",
        )
    assert key not in str(funded.requests)
    assert all(key.encode() not in call["payload"].body for call in funded.gateway.calls)
    assert reason == "unsafe"
    assert (await hold(db, funded.run_id, slot)).state == "reserved"
    await finalize(db, funded)
    assert (await hold(db, funded.run_id, slot)).state == "released"
    assert (await hold(db, funded.run_id, SLOT)).state == "settled"
    assert await spent(db, funded.ctx) - funded.before == caller.metrics()["cost_usd"] == PRICE
    assert key not in str(caller.events) + caplog.text


@pytest.mark.parametrize("tool", [False, True])
async def test_echoed_credential_is_billed_but_cannot_be_used_as_an_answer_or_command(
    db, funded, tool
):
    key = "synthetic-example-runner"
    if tool:
        command = {
            "name": "execute_in_skill",
            "arguments": json.dumps({"argv": ["python", "script.py", key]}),
        }
        message = {
            "role": "assistant",
            "tool_calls": [{"type": "function", "id": "run", "function": command}],
        }
        funded.responses = [
            httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "tool_calls", "message": message}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                },
            )
        ]
    else:
        funded.responses = [provider_reply("30 " + key)]
    reply = await ask(funded.caller)
    assert key in funded.caller.secrets
    assert reply.reason_code == "unsafe" and reply.message is None
    assert reply.cost_usd == PRICE
    await finalize(db, funded)
    assert (await hold(db, funded.run_id, SLOT)).state == "settled"
    assert await spent(db, funded.ctx) - funded.before == PRICE


@pytest.mark.parametrize("role", ["runner", "grader"])
async def test_fresh_caller_blocks_either_model_key_before_claiming_its_first_slot(
    db, funded, role
):
    token = set_run_secrets({"unrelated-run"})
    try:
        caller = funded.resume()
        reply = await ask(caller, text=f"결과 synthetic-example-{role}")
        assert get_run_secrets() == {"unrelated-run"}
        assert "unrelated-run" not in caller.secrets
    finally:
        reset_run_secrets(token)
    assert reply.reason_code == "unsafe" and not funded.requests
    assert (await hold(db, funded.run_id, SLOT)).state == "reserved"
    await finalize(db, funded)
    assert (await hold(db, funded.run_id, SLOT)).state == "released"
    assert await spent(db, funded.ctx) == funded.before


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openai_compatible"])
def test_check_uses_the_serialized_message_including_nested_json(provider):
    value = 'local"example\\값'
    case = {"input": "합계", "expected": "30"}
    messages = grading_messages(case, "30 " + value, ["report.csv"])
    body = request_body(provider, "example-grader", messages, [], 1024)
    assert contains_credential(body, [value])
    assert not contains_credential(body, [value + "-different"])
    assert not contains_credential(body, None)


async def test_revalidation_error_restores_the_outer_context(funded, monkeypatch):
    async def changed(*args, **kwargs):
        add_run_secrets(["local-test-value"])
        raise AppError("evaluation_changed", "평가 조건이 바뀌었어요.", 409)

    monkeypatch.setattr(agent_plan, "revalidate", changed)
    token = set_run_secrets({"another-run"})
    try:
        with pytest.raises(AppError) as caught:
            await ask(funded.caller)
        assert caught.value.code == "evaluation_changed"
        assert get_run_secrets() == {"another-run"}
        assert not funded.caller.secrets and not funded.requests
    finally:
        reset_run_secrets(token)
