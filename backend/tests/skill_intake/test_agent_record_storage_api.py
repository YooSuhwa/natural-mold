import json
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.tool import tool_call
from sqlalchemy import select

from app.agent_runtime import evaluation_sandbox, skill_sandbox
from app.models.audit_event import AuditEvent
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.models.skill_usage_event import SkillUsageEvent
from app.services import skill_usage_service
from app.skills.intake import agent_run, agent_trial
from app.skills.intake.evaluation import CRITERIA
from app.skills.intake.rule_grader import grade_trial
from tests.conftest import TestSession
from tests.skill_intake.agent_admission import submit_agent
from tests.skill_intake.agent_trial_fixture import _SECRET, _model
from tests.skill_intake.test_agent_admission import ready as ready
from tests.skill_intake.test_agent_admission import worker as worker
from tests.skill_intake.test_agent_materials import INPUT, SCRIPT

VENDOR = "nvapi-EXAMPLEONLY"
ORIGINAL = "UNSHARED-OUTPUT-BODY"
REDACTED = "<redacted>"


def _bytes(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


def _result(record, call_id):
    return next(
        item
        for step in record["steps"]
        for item in step.get("observation", {}).get("results", ())
        if item["source_call_id"] == call_id
    )


def _responses(planned):
    read = tool_call(name="read_file", args={"file_path": f"/inputs/{INPUT}"}, id="read")
    command = tool_call(
        name="execute_in_skill", args={"argv": ["python", SCRIPT, _SECRET]}, id="run"
    )
    for item in planned:
        if item["arm"] == "with_skill":
            yield AIMessage("", tool_calls=[read])
            yield AIMessage("", tool_calls=[command])
        yield AIMessage("합계는 30입니다.")
        verdict = {
            "goal_met": 1,
            "criteria": dict.fromkeys(CRITERIA, True),
            "reason": f"확인 {_SECRET} {VENDOR}",
        }
        yield AIMessage(json.dumps(verdict, ensure_ascii=False))


async def _isolated_report(workspace, hooks, argv, timeout_seconds, observer):
    key = uuid4()
    assert await hooks.reserve(key)
    try:
        assert await hooks.bind(key, "evaluation-sandbox")
        await hooks.authorize(argv)
        command = {
            "state": "finished",
            "skill": workspace.slug,
            "argv": argv,
            "started": True,
            "returncode": 0,
            "stdout": f"합계 30 {_SECRET}",
            "stderr": f"처리 정보 {_SECRET}",
            "sandbox_id": "evaluation-sandbox",
        }
        observer(command)
        workspace.replace_outputs({f"{_SECRET}.txt": ORIGINAL.encode()})
        return command
    finally:
        assert await hooks.release(key)


async def _grade_at_size(size, unsafe, **kwargs):
    if not kwargs["has_skill"]:
        return await grade_trial(**kwargs)
    record = kwargs["record"]
    record.policy_violation = unsafe
    read = record.record["steps"][1]["tool_calls"][0]
    read["arguments"]["extra"] = {_SECRET: [{"client_secret": "DO-NOT-STORE"}, {VENDOR: _SECRET}]}
    assert "sales" in _result(record.record, "read")["content"]
    preview = (await grade_trial(**kwargs))["record"]
    assert preview and _result(preview, "read")["content"] == ""
    remaining = size - _bytes(preview) - len(REDACTED)
    filler = "가" * (remaining // 3) + "x" * (remaining % 3)
    _result(record.record, "run")["content"] += _SECRET + filler
    _result(preview, "run")["content"] += REDACTED + filler
    assert _bytes(preview) == size
    result = await grade_trial(**kwargs)
    if size == 524288:
        assert result["record"] == preview
    return result


async def _skill_activity(client, skill_id, base):
    skill_url = f"/api/skills/{skill_id}"
    responses = [
        await client.get(url)
        for url in (
            skill_url,
            f"{skill_url}/usage",
            f"{skill_url}/evaluations/version-stats",
            f"{base}/runs",
            f"{base}/runs?kind=answer",
        )
    ]
    assert all(response.status_code == 200 for response in responses)
    skill, usage, stats, history, answers = (response.json() for response in responses)
    assert history == answers == []
    assert usage["evaluation_run_count"] == usage["chat_execution_count"] == 0
    return skill["latest_evaluation_summary"], skill["health"], stats


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize(
    ("size", "unsafe", "status"),
    [
        (524288, False, "available"),
        (524289, False, "unavailable"),
        (524289, True, "unavailable"),
    ],
)
async def test_masked_record_size_and_judgment_round_trip(
    size, unsafe, status, db, client, ready, worker, monkeypatch, caplog
):
    _, skill, path = ready
    checks = [{"type": kind, "script": SCRIPT} for kind in ("script_invoked", "command_succeeded")]
    case = {
        "input": "표의 합계를 계산해 줘",
        "expected": "합계 30",
        "files": [INPUT],
        "expected_skill": skill.slug,
        "expected_script": SCRIPT,
        "checks": checks,
    }
    root = path.rsplit("/", 1)[0]
    saved = await client.post(root, json={"name": "집계 기록", "evals": [case]})
    assert saved.status_code == 201, saved.text
    base = f"{root}/{saved.json()['id']}"
    before = await _skill_activity(client, skill.id, base)
    run_id, _, _ = await submit_agent(client, base, options={"case_indexes": [0]})
    item = worker.pop_next(kind="agent")
    assert item and item.run_id == run_id
    run = await db.get(Run, run_id)
    _model(monkeypatch, *_responses(run.run_config["quote"]["trials"]))
    monkeypatch.setattr(
        agent_run, "evaluation_sandbox_reason", skill_sandbox.evaluation_sandbox_reason
    )
    monkeypatch.setattr(evaluation_sandbox, "run_evaluation_sandbox", _isolated_report)

    async def at_boundary(**kwargs):
        return await _grade_at_size(size, unsafe, **kwargs)

    monkeypatch.setattr(agent_trial, "grade_trial", at_boundary)
    await db.commit()
    monkeypatch.setattr(worker, "_session_factory", TestSession)
    monkeypatch.setattr(skill_usage_service, "async_session", TestSession)
    await worker._execute_run(item)
    await db.refresh(run)
    assert run.status == "completed", run.summary
    assert await _skill_activity(client, skill.id, base) == before
    runs = await client.get(f"{base}/runs?kind=agent")
    assert runs.status_code == 200
    exposed = runs.json()[0]
    assert exposed["id"] == str(run_id)
    assert exposed["status"] == "completed" and exposed["completed_trials"] == 2
    assert exposed["summary"]["passed_count"] == int(not unsafe)
    assert exposed["summary"]["failed_count"] == int(unsafe)
    assert exposed["summary"]["without_skill"]["passed_count"] == 1
    assert exposed["case_results"] == [
        {"case_index": 0, "with_skill_pass_rate": int(not unsafe), "without_skill_pass_rate": 1}
    ]
    path = f"{base}/runs/{run_id}/trials"
    listing = await client.get(path)
    assert listing.status_code == 200
    rows = {row["arm"]: row for row in listing.json()}
    baseline = rows["without_skill"]
    assert baseline["goal_met"] == 1 and baseline["passed"] is True
    assert baseline["scores"]["skill_execution"] is None
    assert baseline["scores"]["skill_efficiency"] is None
    assert [(c["applicable"], c["passed"]) for c in baseline["checks"]] == [(False, None)] * 2
    public = rows["with_skill"]
    assert public["goal_met"] == 1 and public["passed"] is (not unsafe)
    assert public["scores"]["security"] == 1
    assert "security_passed" not in public["scores"]
    assert public["reason_code"] == ("unsafe" if unsafe else None)
    assert [(c["applicable"], c["passed"]) for c in public["checks"]] == [(True, True)] * 2
    assert {"record", "files", "grade"}.isdisjoint(public)
    trial_id = UUID(public["id"])
    detail = await client.get(f"{path}/{trial_id}")
    assert detail.status_code == 200 and "no-store" in detail.headers["cache-control"]
    payload = detail.json()
    assert public["record_status"] == payload["record_status"] == status
    assert {key: payload[key] for key in public} == public
    async with TestSession() as fresh:
        assert (
            await fresh.scalar(select(SkillUsageEvent.skill_id).filter_by(skill_id=skill.id))
            is None
        )
        persisted = await fresh.get_one(Trial, trial_id)
        assert persisted.run_id == run_id
        assert persisted.scores and persisted.scores["goal_met"] == public["goal_met"]
        assert persisted.scores["security_passed"] is (not unsafe)
        assert persisted.passed == public["passed"] and persisted.checks == public["checks"]
        traces = [
            persisted.record,
            persisted.grade,
            persisted.files,
            persisted.checks,
            persisted.scores,
        ]
        for key in ("record", "files", "grade"):
            assert getattr(persisted, key) == payload[key]
        audit = (
            await fresh.scalars(
                select(AuditEvent).filter_by(
                    run_id=str(run_id), action="skill_security.sandbox_run"
                )
            )
        ).one()
        assert audit.event_metadata is not None
        assert audit.event_metadata["trial_id"] == str(trial_id)
        assert audit.outcome == "success"
        audits = [item.event_metadata for item in await fresh.scalars(select(AuditEvent))]
        summary = await fresh.get_one(Run, run_id)
        assert summary.summary == exposed["summary"]
        assert summary.case_results == exposed["case_results"]
        traces.extend([summary.summary, summary.usage, summary.benchmark, summary.case_results])
    if size == 524288:
        record = payload["record"]
        assert _bytes(record) == size
        assert record["schema_version"] == "ATIF-v1.2" and record["session_id"] == str(trial_id)
        assert record["steps"][0]["source"] == "user" and record["steps"][-1]["source"] == "agent"
        for step in record["steps"]:
            if "tool_calls" in step:
                assert [call["tool_call_id"] for call in step["tool_calls"]] == [
                    value["source_call_id"] for value in step["observation"]["results"]
                ]
        assert payload["grade"]["reason"] == "확인 <redacted> nvapi-<redacted>"
        assert payload["files"][0]["name"] == "<redacted>.txt"
        assert _result(record, "read")["content"] == ""
        assert REDACTED in _result(record, "run")["content"]
        assert "nvapi-<redacted>" in json.dumps(
            record["steps"][1]["tool_calls"], ensure_ascii=False
        )
    else:
        assert all(payload[key] is None for key in ("record", "grade", "files"))
    snapshot = json.dumps([traces, audits, payload, rows, runs.json()], ensure_ascii=False)
    for hidden in (
        _SECRET,
        VENDOR,
        "DO-NOT-STORE",
        ORIGINAL,
        "sales\\n10\\n20",
        "findings",
        "details",
    ):
        assert hidden not in snapshot and hidden not in caplog.text
