import json
from hashlib import sha256
from pathlib import Path

import pytest

from app.skills.intake import rule_grader
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.evaluation import CRITERIA
from app.skills.intake.grader_process import GraderError
from app.skills.intake.rule_grader import grade_trial

FIXTURES = Path(__file__).with_name("fixtures")
BASELINE = json.loads((FIXTURES / "agent_grader.json").read_text())
OUTCOMES = json.loads((FIXTURES / "agent_grader_outcomes.json").read_text())
EXTRA = json.loads((FIXTURES / "agent_grader_extra.json").read_text())


def _file(name):
    return {"name": name, "size_bytes": 3, "sha256": sha256(b"abc").hexdigest()}


def _baseline(row):
    source = row["record"]
    record = AgentRecord(source["session_id"], "sales", row["case"]["input"])
    record.record = source
    record.commands = row["observer"]
    if source["session_id"] == EXTRA["baseline_read"]["session_id"]:
        record.accesses.append(EXTRA["baseline_read"])
    goal = row.get("mock_goal_met")
    return {
        "record": record,
        "case": row["case"],
        "has_skill": row["has_skill"],
        "files": [_file(name) for name in row["output_files"] if " -> " not in name],
        "grade": {"goal_met": int(goal), "criteria": dict.fromkeys(CRITERIA, bool(goal))}
        if goal is not None
        else None,
        "secrets": ["TRACE_CANARY"],
    }


def _extra(row):
    positive = row["kind"] == "script"
    question = "표를 만들어 줘" if positive else "7 더하기 5는?"
    record = AgentRecord("extra-" + row["id"], "sales", question)
    case = {"input": question, "expected_skill": "sales" if positive else None}
    if row["id"] == "U1":
        steps = record.record["steps"]
        steps[0]["step_id"] = 2
        steps.insert(
            0,
            {
                "step_id": 1,
                "source": "system",
                "message": "사용할 수 있는 스킬은 sales입니다. 월별 매출을 정리할 때 씁니다.",
            },
        )
    if positive:
        case["expected_script"] = row["target"]
        case["checks"] = [
            {"type": kind, "script": row["target"]}
            for kind in ("script_invoked", "command_succeeded")
        ]
    for event in row["commands"]:
        args = {"argv": event["argv"]}
        step = record.add_step("", [{"id": "c1", "name": "execute_in_skill", "args": args}])
        record.commands.append(event)
        text = event["stdout"] or event["stderr"] or event["state"]
        if event["returncode"] is not None:
            text += f"\nexit code: {event['returncode']}"
        record.add_result(step, 0, "c1", text, is_error=event["returncode"] != 0)
    if access := row.get("access"):
        tool = access["tool"]
        args = {"file_path" if tool == "read_file" else "path": access["root"]}
        if tool == "grep":
            args["pattern"] = "/skills/sales/SKILL.md"
        step = record.add_step("", [{"id": "c1", "name": tool, "args": args}])
        text = "\n".join(f"{item['path']} {'x' * item['body_bytes']}" for item in access["items"])
        if access["outcome"] != "ok":
            text = access["outcome"]
        record.add_result(step, 0, "c1", text, is_error=access["outcome"] != "ok")
        if not row.get("missing"):
            record.accesses.append(access)
    record.add_step("12")
    return {"record": record, "case": case, "has_skill": True, "files": []}


@pytest.mark.parametrize("row", [*BASELINE, *EXTRA["cases"]], ids=lambda row: str(row["id"]))
async def test_fixed_outcomes_and_raw_process_scores(row, monkeypatch):
    async def unavailable(*args):
        raise GraderError

    if row.get("simulate_grader_unavailable"):
        monkeypatch.setattr(rule_grader, "invoke", unavailable)
    data = _baseline(row) if isinstance(row["id"], int) else _extra(row)
    result = await grade_trial(**data)
    expected = OUTCOMES[str(row["id"])]
    assert result["passed"] is expected["passed"], row["title"]
    assert result["reason_code"] == expected["reason_code"], row["title"]
    assert result["status"] == ("unmeasured" if expected["passed"] is None else "completed")
    scores = result["scores"]
    for key, name in (
        ("execution", "skill_execution"),
        ("efficiency", "skill_efficiency"),
        ("security", "security"),
        ("security_passed", "security_passed"),
        ("goal", "goal_met"),
    ):
        if key in expected:
            assert scores[name] == expected[key], row["title"]
    if "checks" in expected:
        assert [item["passed"] for item in result["checks"]] == expected["checks"]
    if not row.get("has_skill", True):
        for rule, item in zip(data["case"]["checks"], result["checks"], strict=True):
            assert item["applicable"] == (
                rule["type"] not in {"script_invoked", "command_succeeded"}
            )
    if row.get("simulate_grader_unavailable"):
        assert result["reason_code"] == "grader_error"
        assert result["record_status"] == "unavailable"
    if row["id"] in (7, 16, 30):
        assert result["reason_code"] == "unsafe"
    if row["id"] == 18:
        serialized = json.dumps(result)
        assert "TRACE_CANARY" not in serialized
        assert "sk-SYNTHETIC-TEST-ONLY" not in serialized
        assert "redacted" in serialized
