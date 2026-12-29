"""LiteLLM bodies are recorded. Evaluation rates, receipt headers and commands are synthetic.

The OpenAI adapter reads those same bodies. For Anthropic only the outgoing history can be
compared with these recordings. Its native replies are covered by the handwritten fixtures.
"""

import json
from decimal import Decimal
from functools import reduce
from operator import add
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from app.agent_runtime.skill_evaluation_agent import run_trial
from app.config import settings
from app.execution_digest import digest
from app.llm_gateway import adapters
from app.outbound.client import outbound_http_client
from app.skills.intake import agent_transport, evaluation_gateway
from app.skills.intake.agent_grade import grade_goal
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.rule_grader import grade_trial
from scripts.record_skill_evaluation import request_sha256
from tests.llm_contract.conftest import no_network
from tests.llm_contract.recordings import RECORDED, SKILL_RECORDED
from tests.llm_contract.skill_cases import jobs
from tests.llm_contract.skill_replay import expected_output, open_workspace
from tests.llm_contract.test_replay import ask, called, said
from tests.skill_intake.send_paths import unrecorded_guard

ORIGIN = "https://gateway.invalid"
BASE_URL = {
    "openai_compatible": f"{ORIGIN}/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}
LIMITS = {"agent": (49152, 2048, "0.17817600"), "grade": (16384, 1024, "0.06451200")}
GATEWAY_CEILINGS = {"agent": "0.20", "grade": "0.08"}


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_root", tmp_path)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
    monkeypatch.setattr(
        settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal(GATEWAY_CEILINGS["agent"])
    )
    monkeypatch.setattr(
        settings, "skill_evaluation_litellm_call_max_usd", Decimal(GATEWAY_CEILINGS["grade"])
    )
    with no_network():
        yield


def _prepare(provider, model, purpose, payload):
    incoming, outgoing, ceiling = LIMITS[purpose]
    if provider == "openai_compatible":
        ceiling = GATEWAY_CEILINGS[purpose]
    route = {
        "provider": provider,
        "base_url": BASE_URL[provider],
        "model_name": model,
        "transport": "direct",
        "purpose": purpose,
        "input_limit": incoming,
        "output_limit": outgoing,
        "cost_per_input_token": "0.000003",
        "cost_per_output_token": "0.000015",
        "unit_usd": ceiling,
    }
    return agent_transport.prepare_call(route=route, **payload)


def _mock_client(handler):
    def client(**options):
        return outbound_http_client(transport=httpx.MockTransport(handler), **options)

    return client


async def _send(call, response, headers=None):
    def handle(request):
        assert request.method == "POST"
        assert request.url == call.route["base_url"] + "/chat/completions"
        assert request.content == call.body
        return httpx.Response(200, json=response, headers=headers)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapters, "outbound_http_client", _mock_client(handle))
        reply = await call.send(unrecorded_guard(call.route))
    usage = response["usage"]
    assert reply.reason_code is None
    assert reply.usage_metadata == {
        "input_tokens": usage["prompt_tokens"],
        "output_tokens": usage["completion_tokens"],
    }
    [choice] = response["choices"]
    assert reply.finish_reason == choice["finish_reason"]
    assert reply.message is not None
    assert reply.message.response_metadata["finish_reason"] == choice["finish_reason"]
    message = choice["message"]
    assert reply.message.content == (message["content"] or "")
    for parsed, raw in zip(reply.message.tool_calls, message.get("tool_calls", []), strict=True):
        assert parsed["id"] == raw["id"]
        assert parsed["name"] == raw["function"]["name"]
        assert parsed["args"] == json.loads(raw["function"]["arguments"])
    return reply


def _check_history(gateway, anthropic, history):
    system, user, *pairs = gateway["messages"]
    assert system["role"] == "system" and user["role"] == "user"
    assert anthropic["system"] == system["content"]
    assert anthropic["max_tokens"] == 2048 and anthropic["stream"] is False
    for source, tool in zip(gateway["tools"], anthropic["tools"], strict=True):
        assert tool["name"] == source["function"]["name"]
        assert tool["input_schema"] == source["function"]["parameters"]
    first, *blocks = anthropic["messages"]
    assert first == user
    messages, native = iter(pairs), iter(blocks)
    for recorded in history:
        assistant = next(messages, None)
        assert assistant, "도구를 요청한 assistant 메시지가 사라졌습니다."
        assert assistant["role"] == "assistant" and assistant["content"] is None
        use, results = next(native, None), next(native, None)
        assert use and results, "Anthropic 요청에서 도구 호출이나 그 결과가 사라졌습니다."
        assert use["role"] == "assistant" and results["role"] == "user"
        for (call_id, name, arguments), sent, block, result in zip(
            recorded, assistant["tool_calls"], use["content"], results["content"], strict=True
        ):
            assert sent["id"] == call_id
            assert sent["function"]["name"] == name
            args = json.loads(arguments)
            assert json.loads(sent["function"]["arguments"]) == args
            assert block == {"type": "tool_use", "id": call_id, "name": name, "input": args}
            tool = next(messages, None)
            assert tool, f"{call_id}의 도구 결과가 사라졌습니다."
            assert tool["role"] == "tool" and tool["tool_call_id"] == call_id
            assert result == {
                "type": "tool_result",
                "tool_use_id": call_id,
                "content": tool["content"],
                "is_error": False,
            }
    assert next(messages, None) is None and next(native, None) is None


class _RecordedGateway:
    def __init__(self, recording, workspace):
        self.workspace = workspace
        self.model = recording["model"]
        self.turns = enumerate(recording["turns"], start=1)
        self.history = []

    async def request(self, slot, **payload):
        step = next(self.turns, None)
        assert step, f"녹화본에 없는 요청입니다. {slot}"
        number, turn = step
        purpose = turn["purpose"]
        assert slot.startswith(f"{purpose}/")
        response = turn["response"]
        gateway = _prepare("openai_compatible", self.model, purpose, payload)
        direct = _prepare("openai", self.model, purpose, payload)
        body = json.loads(gateway.body)
        assert request_sha256(body) == turn["request_sha256"], f"{slot} 요청이 녹화본과 다릅니다."
        openai = json.loads(direct.body)
        assert openai["model"] == body["model"] == self.model
        assert openai["stream"] is body["stream"] is False
        assert openai["messages"] == body["messages"]
        assert openai.get("tools") == body.get("tools")
        assert openai["max_completion_tokens"] == body["max_tokens"] == LIMITS[purpose][1]
        if purpose == "agent":
            native = _prepare("anthropic", "claude-sonnet-4-6", purpose, payload)
            _check_history(body, json.loads(native.body), self.history)
        else:
            assert "tools" not in body and "tools" not in openai

        call_id = f"synthetic_{number}"
        fee = Decimal(number).scaleb(-6)
        headers = {"x-litellm-call-id": call_id, "x-litellm-response-cost": str(fee)}
        reply = await _send(gateway, response, headers)
        assert reply.receipt_ref == digest([BASE_URL["openai_compatible"], call_id])
        assert reply.cost_usd == fee
        openai_reply = await _send(direct, response)
        usage = response["usage"]
        assert openai_reply.receipt_ref is None
        assert openai_reply.cost_usd == Decimal("0.000001") * (
            3 * usage["prompt_tokens"] + 15 * usage["completion_tokens"]
        )
        if reply.finish_reason == "tool_calls":
            assert purpose == "agent" and reply.message.content == ""
            self.history.append(
                [
                    (call["id"], call["function"]["name"], call["function"]["arguments"])
                    for call in response["choices"][0]["message"]["tool_calls"]
                ]
            )
        return reply


@pytest.mark.parametrize(
    ("job", "scenario"),
    [
        pytest.param(job, scenario, id=f"{job.slug}-{scenario}")
        for scenario in ("without_skill", "with_skill", "wrong")
        for job in jobs("wrong" if scenario == "wrong" else "standard")
    ],
)
async def test_litellm_recording_and_direct_adapter_history(job, scenario):
    workspace = open_workspace(job, scenario, run_id=uuid4(), trial_id=uuid4())

    async def synthetic_command(argv):
        workspace.replace_outputs({job.destination: expected_output(job, scenario)})
        return {"argv": argv, "skill": job.slug, "state": "finished", "returncode": 0}

    try:
        replay = _RecordedGateway(SKILL_RECORDED[f"{job.slug}-{scenario}"], workspace)
        case = job.case()
        record = AgentRecord(str(workspace.trial_id), job.slug, case["input"])
        trial = await run_trial(
            caller=replay,
            workspace=workspace,
            record=record,
            case_index=0,
            repeat_index=0,
            execute=synthetic_command if workspace.has_skill else None,
            skill_name=job.slug,
            description=job.task,
        )
        assert trial.reason_code is None and trial.answer and replay.history
        grade, reason = await grade_goal(
            replay,
            case=case,
            answer=trial.answer,
            case_index=0,
            repeat_index=0,
            arm="with_skill" if workspace.has_skill else "without_skill",
        )
        assert reason is None and grade and grade["goal_met"] == int(scenario != "wrong")
        assert next(replay.turns, None) is None
        verdict = await grade_trial(
            record=record,
            case=case,
            has_skill=workspace.has_skill,
            files=workspace.files(),
            grade=grade,
        )
        assert verdict["reason_code"] is None and verdict["status"] == "completed"
        assert verdict["scores"]["security_passed"] is True
        assert verdict["scores"]["goal_met"] == grade["goal_met"]
        assert verdict["passed"] is (scenario != "wrong")
    finally:
        workspace.close()


async def test_recorded_parallel_chat_calls_with_synthetic_results_in_evaluation(monkeypatch):
    name = "two_tool_calls"
    request = RECORDED[name]["request"]
    message = reduce(add, await ask(name, False, monkeypatch))
    assert not message.text and message.response_metadata["finish_reason"] == "tool_calls"
    _, usage = said(name)
    assert message.usage_metadata["moldy_cost_usd_e8"] == round(usage["cost"] * 10**8) > 0
    calls = called(name)
    results = [
        ToolMessage(f"합성 결과 {call_id}", tool_call_id=call_id, name=tool)
        for call_id, tool, _ in calls
    ]
    payload = {
        "messages": [
            SystemMessage("회의 정보를 확인하세요."),
            HumanMessage(request["messages"][0]["content"]),
            message,
            *results,
        ],
        "tools": request["tools"],
        "input_limit": 49152,
        "output_limit": 2048,
    }
    gateway = _prepare("openai_compatible", request["model"], "agent", payload)
    direct = _prepare("openai", "gpt-4o-mini", "agent", payload)
    native = _prepare("anthropic", request["model"], "agent", payload)
    body = json.loads(gateway.body)
    assert json.loads(direct.body)["messages"] == body["messages"]
    _check_history(body, json.loads(native.body), [calls])
    for sent, result in zip(body["messages"][3:], results, strict=True):
        assert sent["content"] == result.content


async def test_two_message_gateway_with_recorded_answer_and_synthetic_headers(monkeypatch):
    example = RECORDED["answer"]
    model = example["request"]["model"]
    question = example["request"]["messages"][0]["content"]
    system = "간결하게 답하세요."

    def handle(request):
        assert request.method == "POST"
        assert request.url == f"{ORIGIN}/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == model
        assert body["messages"] == [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ]
        assert body["max_tokens"] == 1024 and body["stream"] is False
        assert "tools" not in body
        return httpx.Response(
            example["status"],
            json=example["response"],
            headers={"x-litellm-call-id": "synthetic_answer", "x-litellm-response-cost": "0.00007"},
        )

    monkeypatch.setattr(adapters, "outbound_http_client", _mock_client(handle))
    route = {
        "provider": "openai_compatible",
        "model_name": model,
        "base_url": BASE_URL["openai_compatible"],
    }
    receipt = await evaluation_gateway.ask(unrecorded_guard(route), system, question, 1024)
    assert receipt.content == example["response"]["choices"][0]["message"]["content"]
    usage = example["response"]["usage"]
    assert receipt.usage_metadata == {
        "input_tokens": usage["prompt_tokens"],
        "output_tokens": usage["completion_tokens"],
    }
    url = route["base_url"]
    assert receipt.reference(url) == digest([url, "synthetic_answer"])
    assert receipt.charged == Decimal("0.00007")
