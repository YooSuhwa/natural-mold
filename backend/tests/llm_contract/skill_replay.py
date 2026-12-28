"""Replay recorded LiteLLM turns with either a synthetic command or a dedicated sandbox."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import UUID

import httpx
import pytest

from app.agent_runtime.skill_evaluation_agent import run_trial
from app.agent_runtime.skill_evaluation_tools import ExecuteCommand
from app.config import settings
from app.execution_digest import canonical_bytes
from app.llm_gateway import adapters
from app.outbound.client import outbound_http_client
from app.skills.intake import agent_transport
from app.skills.intake.agent_evidence import observe
from app.skills.intake.agent_grade import grade_goal
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.agent_workspace import TrialWorkspace
from app.skills.intake.rule_grader import grade_trial
from scripts.record_skill_evaluation import RECORDED, from_responses, request_sha256
from tests.llm_contract.skill_cases import Job
from tests.skill_intake.send_paths import unrecorded_guard

_ORIGIN = "https://gateway.invalid"
_SYNTHETIC_COST = "0.00000100"
_WRONG = {
    "sales-rollup": "item,total\nmug,970\npen,700",
    "tidy-notes": "나무 접시\n종이컵\n유리컵",
    "colors-to-json": '[{"name":"blue","count":"4"},{"name":"green","count":"11"}]',
}


def expected_output(job: Job, scenario: str) -> bytes:
    assert scenario in ("with_skill", "wrong")
    value = _WRONG[job.slug] if scenario == "wrong" else job.expected
    return (value + "\n").encode()


def open_workspace(job: Job, scenario: str, *, run_id: UUID, trial_id: UUID) -> TrialWorkspace:
    with_skill = scenario != "without_skill"
    skill = tuple((k, v.encode()) for k, v in job.contents.items() if k != job.path)
    return TrialWorkspace.open(
        run_id=run_id,
        trial_id=trial_id,
        slug=job.slug,
        scripts=(f"scripts/{job.script}",) if with_skill else (),
        skill=skill if with_skill else (),
        inputs=((job.path, job.data.encode()),),
    )


class _Caller:
    def __init__(self, job: Job, scenario: str, workspace: TrialWorkspace) -> None:
        self.workspace = workspace
        self.arm = "with_skill" if workspace.has_skill else "without_skill"
        path = RECORDED / f"{job.slug}-{scenario}.json"
        recording = json.loads(path.read_bytes())
        assert recording["skill"] == job.slug and recording["scenario"] == scenario
        self.model = recording["model"]
        self.expected = recording["turns"]
        self.turns = iter(self.expected)
        self.exchanges: list[tuple[str, bytes, httpx.Response]] = []
        self.name = path.name
        self.sent = {"agent": 0, "grade": 0}

    def respond(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == f"{_ORIGIN}/v1/chat/completions"
        turn = next(self.turns, None)
        assert turn, f"{self.name}에 없는 추가 모델 요청입니다."
        purpose = turn["purpose"]
        number = self.sent[purpose]
        assert request_sha256(json.loads(request.content)) == turn["request_sha256"], (
            f"{self.name}의 {purpose} {number + 1}단계 요청이 녹화할 때와 다릅니다. "
            "지침, 도구 정의, 앞 단계의 결과를 확인한 뒤 의도한 변경만 다시 녹화하세요."
        )
        self.sent[purpose] += 1
        headers = {
            "x-litellm-call-id": f"synthetic_{purpose}_{number}",
            "x-litellm-response-cost": _SYNTHETIC_COST,
            "x-litellm-model-group": self.model,
            "x-litellm-attempted-fallbacks": "0",
        }
        response = httpx.Response(200, json=turn["response"], headers=headers)
        self.exchanges.append((purpose, request.content, response))
        return response

    def client(self, **options):
        return outbound_http_client(transport=httpx.MockTransport(self.respond), **options)

    async def request(self, slot, *, messages, tools, input_limit, output_limit):
        purpose = slot.split("/")[0]
        number = self.sent[purpose]
        assert slot == f"{purpose}/0/0/{self.arm}/{number}"
        route = {
            "provider": "openai_compatible",
            "base_url": f"{_ORIGIN}/v1",
            "transport": "direct",
            "purpose": purpose,
            "model_name": self.model,
            "input_limit": input_limit,
            "output_limit": output_limit,
            "cost_per_input_token": "0.000001",
            "cost_per_output_token": "0.000001",
            "unit_usd": "1.00",
        }
        call = agent_transport.prepare_call(
            route=route,
            messages=messages,
            tools=tools,
            input_limit=input_limit,
            output_limit=output_limit,
        )
        response = await call.send(unrecorded_guard(route))
        assert self.sent[purpose] == number + 1
        assert response.reason_code is None
        assert response.cost_usd == Decimal(_SYNTHETIC_COST)
        return response


def _check_work(job: Job, scenario: str, workspace: TrialWorkspace, record: AgentRecord):
    assert workspace.outputs.keys() == {job.destination}
    actual = workspace.outputs[job.destination]
    evidence = observe(record, has_skill=workspace.has_skill, positive=True)
    assert evidence.used is workspace.has_skill
    if not workspace.has_skill:
        assert evidence.commands == []
        assert any(
            a["root"] == f"/inputs/{job.path}" and a["outcome"] == "ok" for a in record.accesses
        )
        if job.destination.endswith(".json"):
            assert canonical_bytes(json.loads(actual)) == canonical_bytes(json.loads(job.expected))
        else:
            assert actual.decode().removesuffix("\n") == job.expected
        return
    assert actual == expected_output(job, scenario)
    [command] = record.commands
    binary = "python" if job.script.endswith(".py") else "node"
    assert command["argv"] == [binary, f"scripts/{job.script}"]
    assert command["state"] == "finished" and command["returncode"] == 0
    guide = f"/skills/{job.slug}/SKILL.md"
    output = f"/outputs/{job.destination}"
    reads = {
        a["root"]: a for a in record.accesses if a["tool"] == "read_file" and a["outcome"] == "ok"
    }
    assert reads[guide]["items"][0]["body_bytes"] == len(workspace.skill["SKILL.md"])
    assert reads[output]["items"][0]["body_bytes"] == len(actual)
    assert reads[guide]["step_id"] < command["step_id"] < reads[output]["step_id"]


async def replay(
    monkeypatch: pytest.MonkeyPatch,
    job: Job,
    scenario: str,
    workspace: TrialWorkspace,
    execute: ExecuteCommand,
) -> dict:
    assert workspace.has_skill is (scenario != "without_skill")
    case = job.case()
    record = AgentRecord(str(workspace.trial_id), job.slug, case["input"])
    caller = _Caller(job, scenario, workspace)
    with monkeypatch.context() as patch:
        patch.setattr(settings, "skill_evaluation_litellm_origin", _ORIGIN)
        patch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("1.00"))
        patch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", None)
        patch.setattr(adapters, "outbound_http_client", caller.client)
        trial = await run_trial(
            caller=caller,
            workspace=workspace,
            record=record,
            case_index=0,
            repeat_index=0,
            execute=execute if workspace.has_skill else None,
            skill_name=job.slug,
            description=job.task,
        )
        assert trial.reason_code is None and trial.answer
        assert trial.answer == record.record["steps"][-1]["message"]
        _check_work(job, scenario, workspace, record)
        grade, reason = await grade_goal(
            caller, case=case, answer=trial.answer, case_index=0, repeat_index=0, arm=caller.arm
        )
        assert reason is None and grade and grade["reason"]
        assert next(caller.turns, None) is None, f"{caller.name}에 재생하지 않은 응답이 있습니다."
    captured = from_responses(job.slug, scenario, caller.exchanges, (_ORIGIN,))
    assert captured["turns"] == caller.expected, f"{caller.name}의 재생 전후 녹화본이 다릅니다."
    result = await grade_trial(
        record=record,
        case=case,
        has_skill=workspace.has_skill,
        files=workspace.files(),
        grade=grade,
    )
    assert result["status"] == "completed" and result["reason_code"] is None
    assert result["files"] == workspace.files()
    assert result["record_status"] == "available"
    assert result["scores"]["security_passed"] is True
    for check, rule in zip(result["checks"], case["checks"], strict=True):
        script = rule["type"] in ("script_invoked", "command_succeeded")
        assert check["applicable"] is (not script or workspace.has_skill)
        assert check["passed"] is (True if check["applicable"] else None)
    assert result["scores"]["goal_met"] == result["grade"]["goal_met"] == int(scenario != "wrong")
    assert result["passed"] is (scenario != "wrong")
    return result
