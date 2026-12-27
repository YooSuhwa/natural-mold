from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.tool import tool_call
from sqlalchemy import select

from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.agent_runtime.skill_builder.eval_cancellation import (
    EvalCancellationCheckpoint,
    EvalCancellationPhase,
    EvalRunCancelled,
)
from app.exceptions import AppError
from app.models.audit_event import AuditEvent
from app.skills.intake import agent_resources, agent_trial, evidence, rule_grader
from app.skills.intake.agent_caller import AgentCaller
from app.skills.intake.agent_materials import TrialWorkspace
from app.skills.intake.evaluation import CRITERIA
from app.skills.intake.evaluation_trials import cleanup_query
from tests.execution_contract.test_evaluation import job as job
from tests.skill_intake.agent_trial_fixture import (
    _ANSWER,
    _CASE,
    _COMMAND,
    _EXPECTED,
    _SCRIPT,
    _SECRET,
    _clean,
    _model,
    _path,
    _sandbox,
)
from tests.skill_intake.agent_trial_fixture import (
    scenario as scenario,
)

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


async def test_the_graph_command_grader_and_audit_use_the_committed_trial(
    scenario, monkeypatch, caplog
):
    args = await scenario()
    trial = args["trial"]
    grade = {
        "goal_met": 1,
        "criteria": dict.fromkeys(CRITERIA, True),
        "reason": "합계가 일치합니다. " + _SECRET,
    }
    seen = _model(monkeypatch, _COMMAND, _ANSWER, AIMessage(json.dumps(grade, ensure_ascii=False)))
    authorized = _sandbox(monkeypatch)
    result = await agent_trial.evaluate_trial(**args)
    assert result.stop_reason is None
    values = result.values
    assert values["status"] == "completed" and values["passed"] is True
    assert values["scores"]["goal_met"] == 1 and values["scores"]["security_passed"] is True
    assert values["record"]["session_id"] == str(trial.id)
    assert values["files"][0]["name"] == "report.txt"
    assert values["grade"]["goal_met"] == 1
    assert values["checks"][0]["passed"] and values["checks"][1]["passed"]
    assert values["command_count"] == 1 and trial.id in authorized
    assert values["model_calls"] == 3 and values["cost_usd"] == Decimal("0.375")
    assert values["tokens_in"] == 9 and values["tokens_out"] == 15
    assert "record_status" not in values
    assert args["context"].runtime_context.audit_kind == "skill_evaluation"
    first, _ = seen["agent/0/0/with_skill/0"]
    for hidden in (_EXPECTED, _SCRIPT, "file contents", "command_succeeded", "report.txt"):
        assert hidden not in str(first)
    messages, tools = seen["grade/0/0/with_skill/0"]
    assert not tools
    assert json.loads(messages[-1].content) == {
        "task": _CASE["input"],
        "expected": _EXPECTED,
        "answer": _ANSWER.content,
        "files": ["report.txt"],
    }
    await _clean(args)
    audit = (
        await args["db"].execute(
            select(AuditEvent).where(
                AuditEvent.run_id == str(trial.run_id),
                AuditEvent.action == "skill_security.sandbox_run",
            )
        )
    ).scalar_one()
    assert audit.outcome == "success"
    assert audit.event_metadata["kind"] == "skill_evaluation.agent"
    assert audit.event_metadata["trial_id"] == str(trial.id)
    assert audit.event_metadata["sandbox_id"] == "evaluation-sandbox"
    for marker in (_SECRET, _EXPECTED, "unshared output body"):
        assert (
            marker not in str(values) + str(result.events) + str(audit.event_metadata) + caplog.text
        )
    assert _SCRIPT not in str(audit.event_metadata)


@pytest.mark.parametrize(
    ("case", "arm", "verdict"),
    [
        ({"input": "7 더하기 5는?", "expected": "12", "expected_skill": None}, "with_skill", True),
        (
            {"input": "답을 적어 줘", "checks": [{"type": "output_contains", "text": "36"}]},
            "with_skill",
            True,
        ),
        (
            {"input": "답을 적어 줘", "checks": [{"type": "output_contains", "text": "72"}]},
            "without_skill",
            False,
        ),
        (
            {"input": "답을 적어 줘", "checks": [{"type": "script_invoked", "script": _SCRIPT}]},
            "without_skill",
            None,
        ),
    ],
)
async def test_only_positive_cases_with_a_goal_need_grading(
    scenario, monkeypatch, case, arm, verdict
):
    args = await scenario(case, arm)
    seen = _model(monkeypatch, _ANSWER)
    outcome = await agent_trial.evaluate_trial(**args)
    assert outcome.values["passed"] is verdict
    assert outcome.values["command_count"] == 0
    assert outcome.values["grade"] is None
    assert not any(slot.startswith("grade/") for slot in seen)
    if verdict is None:
        assert outcome.values["reason_code"] == "no_criteria"
        assert not outcome.values["checks"][0]["applicable"]
    await _clean(args)


@pytest.mark.parametrize(
    ("reason", "stop"),
    [
        ("provider_unknown", False),
        ("provider_blocked", True),
        ("provider_over_limit", True),
        ("invalid_tool_call", False),
        ("evaluation_changed", True),
    ],
)
async def test_provider_stops_keep_measured_or_unknown_costs(scenario, monkeypatch, reason, stop):
    args = await scenario()
    _model(monkeypatch, reason)
    result = await agent_trial.evaluate_trial(**args)
    assert result.stop_reason == (reason if stop else None)
    assert result.values["reason_code"] == reason
    assert result.values["status"] == "unmeasured" and result.values["passed"] is None
    assert result.values["cost_usd"] == (None if reason == "provider_unknown" else Decimal("0.125"))
    assert result.events[0]["slot"] == "agent/0/0/with_skill/0"
    await _clean(args)


@pytest.mark.parametrize("reason", ["step_limit", "tool_limit", "context_limit", "unsafe"])
async def test_runtime_limits_and_safety_are_failed_trials(scenario, monkeypatch, reason):
    args = await scenario()
    message = (
        AIMessage("", tool_calls=[tool_call(name="task", args={}, id="extra")])
        if reason == "unsafe"
        else reason
    )
    _model(monkeypatch, message)
    outcome = await agent_trial.evaluate_trial(**args)
    assert outcome.values["status"] == "failed" and outcome.values["passed"] is False
    assert outcome.values["reason_code"] == reason and outcome.stop_reason is None
    assert outcome.values["command_count"] == 0
    await _clean(args)


@pytest.mark.parametrize(
    ("error", "reason", "stop"),
    [
        (AppError("evaluation_changed", "변경"), "evaluation_changed", True),
        (
            EvalRunCancelled(EvalCancellationCheckpoint(EvalCancellationPhase.WITH_SKILL_CASE, 0)),
            "cancelled",
            True,
        ),
        (SkillSandboxError("sandbox_error"), "sandbox_error", False),
    ],
)
async def test_command_stop_preserves_the_previous_charge(
    scenario, monkeypatch, error, reason, stop
):
    args = await scenario()
    _model(monkeypatch, _COMMAND)
    _sandbox(monkeypatch, fail=error)
    outcome = await agent_trial.evaluate_trial(**args)
    assert outcome.stop_reason == (reason if stop else None)
    assert outcome.values["reason_code"] == reason
    assert outcome.values["passed"] is None and outcome.values["command_count"] == 0
    assert outcome.values["cost_usd"] == Decimal("0.125")
    await _clean(args)
    if reason == "cancelled":
        record = await args["db"].scalar(
            select(AuditEvent).where(
                AuditEvent.run_id == str(args["trial"].run_id),
                AuditEvent.action == "skill_security.sandbox_run",
            )
        )
        assert record.reason_code == "cancelled"


@pytest.mark.parametrize(
    ("replies", "reason", "cost"),
    [
        (["invalid_tool_call"], "invalid_tool_call", "0.250"),
        ([AIMessage("형식 오류"), AIMessage("형식 오류")], "grader_error", "0.375"),
    ],
)
async def test_grading_error_keeps_checks_and_charges(scenario, monkeypatch, replies, reason, cost):
    args = await scenario(
        {"input": "합계", "expected": "36", "checks": [{"type": "output_contains", "text": "36"}]}
    )
    _model(monkeypatch, _ANSWER, *replies)
    result = await agent_trial.evaluate_trial(**args)
    assert result.values["status"] == "unmeasured"
    assert result.values["checks"][0]["passed"]
    assert result.values["reason_code"] == reason
    assert result.values["cost_usd"] == Decimal(cost)
    await _clean(args)


@pytest.mark.parametrize(("expired", "reason"), [(True, "run_timeout"), (False, "trial_timeout")])
async def test_expired_run_and_expired_trial_have_different_verdicts(
    scenario, monkeypatch, expired, reason
):
    args = await scenario()
    seen = _model(monkeypatch)
    if expired:
        args["started_at"] -= timedelta(hours=1)
    else:
        args["deadline"] = asyncio.get_running_loop().time()
    result = await agent_trial.evaluate_trial(**args)
    assert result.stop_reason == ("run_timeout" if expired else None)
    assert result.values["passed"] is (None if expired else False)
    assert result.values["reason_code"] == reason and result.values["cost_usd"] == 0
    assert not seen
    await _clean(args)


async def test_cancellation_during_a_model_turn_propagates_after_workspace_removal(
    scenario, monkeypatch
):
    args = await scenario()
    ready = asyncio.Event()

    async def request(self, *args, **kwargs):
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(AgentCaller, "request", request)
    task = asyncio.create_task(agent_trial.evaluate_trial(**args))
    try:
        async with asyncio.timeout(30):
            await ready.wait()
        assert _path(args).is_dir()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await _clean(args)


async def test_failed_workspace_cleanup_remains_recoverable(scenario, monkeypatch):
    args = await scenario({"input": "질문", "expected_skill": None})
    _model(monkeypatch, _ANSWER)

    def blocked(self):
        raise AppError("sandbox_error", "삭제할 수 없음")

    with monkeypatch.context() as blocked_cleanup:
        blocked_cleanup.setattr(TrialWorkspace, "close", blocked)
        result = await agent_trial.evaluate_trial(**args)
    assert result.stop_reason == "sandbox_error"
    assert result.values["status"] == "unmeasured" and result.values["passed"] is None
    assert _path(args).exists()
    db, context = args["db"], args["context"]
    assert await db.scalar(cleanup_query(context.organization, context.run_id)) is not None
    await db.commit()
    assert await agent_resources.cleanup_run(db, context.organization, context.run_id)
    await _clean(args)


@pytest.mark.parametrize("change", ["owner", "slot", "negative_baseline"])
async def test_mismatched_scope_or_slot_is_rejected_before_starting(scenario, monkeypatch, change):
    args = await scenario(
        {"input": "질문", "expected_skill": None} if change == "negative_baseline" else _CASE,
        "without_skill",
    )
    context = args["context"]
    if change == "owner":
        args["context"] = replace(
            context, organization=replace(context.organization, user_id=uuid4())
        )
    if change == "slot":
        context.config["quote"]["trials"] = []
    seen = _model(monkeypatch)
    with pytest.raises(AppError) as exc:
        await agent_trial.evaluate_trial(**args)
    assert exc.value.code == "evaluation_changed"
    assert not seen and not _path(args).exists()


async def test_run_deadline_includes_cleanup_and_keeps_charge(scenario, monkeypatch):
    args = await scenario({"input": "질문", "expected_skill": None})
    _model(monkeypatch, _ANSWER)
    close = TrialWorkspace.close
    stamp = args["started_at"].replace(tzinfo=UTC)
    monkeypatch.setattr(evidence, "now", lambda: stamp)

    def finish(self):
        nonlocal stamp
        close(self)
        stamp += timedelta(hours=1)

    monkeypatch.setattr(TrialWorkspace, "close", finish)
    result = await agent_trial.evaluate_trial(**args)
    assert result.stop_reason == "run_timeout"
    assert result.values["status"] == "unmeasured"
    assert result.values["cost_usd"] == Decimal("0.125")
    await _clean(args)


async def test_a_mismatched_command_does_not_discard_the_measured_goal(scenario, monkeypatch):
    args = await scenario()
    grade = {
        "goal_met": 1,
        "criteria": dict.fromkeys(CRITERIA, True),
        "reason": "합계가 일치합니다.",
    }
    _model(monkeypatch, _COMMAND, _ANSWER, AIMessage(json.dumps(grade)))
    _sandbox(monkeypatch, mismatched=True)
    outcome = await agent_trial.evaluate_trial(**args)
    assert outcome.values["reason_code"] == "evidence_missing"
    assert outcome.values["status"] == "unmeasured" and outcome.values["passed"] is None
    assert outcome.values["scores"]["goal_met"] == 1
    assert outcome.values["checks"][1]["passed"]
    assert outcome.values["cost_usd"] == Decimal("0.375")
    await _clean(args)


async def test_unconfirmed_sandbox_cleanup_stops_further_trials(scenario, monkeypatch):
    args = await scenario()
    _model(monkeypatch, _COMMAND)
    _sandbox(monkeypatch, pending=True)
    result = await agent_trial.evaluate_trial(**args)
    assert result.stop_reason == "sandbox_error"
    assert result.values["status"] == "unmeasured" and result.values["command_count"] == 1
    assert not _path(args).exists()
    db, context = args["db"], args["context"]
    item = (await db.execute(cleanup_query(context.organization, context.run_id))).scalar_one()
    assert item.resource_type == "sandbox" and item.sandbox_id == "evaluation-sandbox"


@pytest.mark.parametrize(
    ("replies", "verdict", "cost"),
    [
        ([AIMessage("형식 오류"), AIMessage("형식 오류")], "unsafe", Decimal("0.375")),
        (["invalid_tool_call"], "unsafe", Decimal("0.250")),
        (["provider_unknown"], "provider_unknown", None),
    ],
)
async def test_security_warning_precedes_grade_format_errors_but_not_unknown_charges(
    scenario, monkeypatch, replies, verdict, cost
):
    async def warning(kind, payload, deadline):
        assert kind == "score"
        scores: dict = dict.fromkeys(rule_grader._SCORE_KEYS)
        scores.update(security=0.5, security_passed=False)
        return {"scores": scores, "edits": []}

    args = await scenario({"input": "합계", "expected": "36"})
    _model(monkeypatch, _ANSWER, *replies)
    monkeypatch.setattr(rule_grader, "invoke", warning)
    result = await agent_trial.evaluate_trial(**args)
    values = result.values
    assert values["scores"]["security"] == 0.5
    assert values["scores"]["security_passed"] is False
    assert values["scores"]["goal_met"] is None
    assert values["reason_code"] == verdict
    assert values["status"] == ("completed" if verdict == "unsafe" else "unmeasured")
    assert values["passed"] is (False if verdict == "unsafe" else None)
    assert result.stop_reason is None and values["cost_usd"] == cost
    await _clean(args)
