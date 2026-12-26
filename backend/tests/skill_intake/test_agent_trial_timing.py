import json
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage

from app.agent_runtime import evaluation_sandbox
from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.agent_runtime.skill_builder.eval_cancellation import (
    EvalCancellationCheckpoint,
    EvalCancellationPhase,
    EvalRunCancelled,
)
from app.exceptions import AppError
from app.skills.intake import agent_trial, rule_grader
from app.skills.intake.agent_caller import AgentCaller
from app.skills.intake.agent_materials import AgentMaterials, TrialWorkspace
from app.skills.intake.evaluation import CRITERIA
from tests.execution_contract.test_evaluation import job as job
from tests.skill_intake.agent_trial_fixture import _ANSWER, _COMMAND, _clean, _model, _sandbox
from tests.skill_intake.agent_trial_fixture import scenario as scenario

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


@pytest.mark.parametrize(
    ("stop", "status", "reason", "work", "total", "calls"),
    [
        (None, "completed", None, 97, 106, 3),
        ("grade", "failed", "trial_timeout", 97, 101, 2),
        ("command", "unmeasured", "sandbox_error", 77, 78, 1),
        ("cancel", "unmeasured", "cancelled", 77, 78, 1),
    ],
)
async def test_duration_includes_preparation_and_commands_but_not_grading_or_cleanup(
    scenario, monkeypatch, stop, status, reason, work, total, calls
):
    args = await scenario()
    seconds = 0
    grade = {
        "goal_met": 1,
        "criteria": dict.fromkeys(CRITERIA, True),
        "reason": "합계가 일치합니다.",
    }
    _model(monkeypatch, _COMMAND, _ANSWER, AIMessage(json.dumps(grade)))
    _sandbox(monkeypatch)
    open_trial = AgentMaterials.open_trial
    request = AgentCaller.request
    sandbox = evaluation_sandbox.run_evaluation_sandbox
    close = TrialWorkspace.close

    def prepare(self, **kwargs):
        nonlocal seconds
        seconds += 11
        return open_trial(self, **kwargs)

    async def model(self, slot, **kwargs):
        nonlocal seconds
        if slot.startswith("grade/"):
            seconds += 3
            if stop == "grade":
                raise AppError("trial_timeout", "제한 시간 초과")
        else:
            seconds += 20
        return await request(self, slot, **kwargs)

    async def command(*args):
        nonlocal seconds
        seconds += 46
        if stop == "command":
            raise SkillSandboxError("sandbox_error")
        if stop == "cancel":
            raise EvalRunCancelled(
                EvalCancellationCheckpoint(EvalCancellationPhase.WITH_SKILL_CASE)
            )
        return await sandbox(*args)

    async def score(kind, payload, deadline):
        nonlocal seconds
        assert kind == "score"
        seconds += 5
        scores: dict = dict.fromkeys(rule_grader._SCORE_KEYS)
        scores.update(security=1, security_passed=True)
        return {"scores": scores, "edits": []}

    def cleanup(self):
        nonlocal seconds
        seconds += 1
        return close(self)

    monkeypatch.setattr(agent_trial, "monotonic_ns", lambda: seconds * 1_000_000_000)
    monkeypatch.setattr(AgentMaterials, "open_trial", prepare)
    monkeypatch.setattr(AgentCaller, "request", model)
    monkeypatch.setattr(evaluation_sandbox, "run_evaluation_sandbox", command)
    monkeypatch.setattr(rule_grader, "invoke", score)
    monkeypatch.setattr(TrialWorkspace, "close", cleanup)

    outcome = await agent_trial.evaluate_trial(**args)
    values = outcome.values
    assert (values["status"], values["reason_code"]) == (status, reason)
    assert seconds == total
    assert values["duration_ms"] == work * 1000
    assert values["model_calls"] == calls
    assert values["cost_usd"] == Decimal("0.125") * calls
    assert (values["tokens_in"], values["tokens_out"]) == (3 * calls, 5 * calls)
    await _clean(args)
