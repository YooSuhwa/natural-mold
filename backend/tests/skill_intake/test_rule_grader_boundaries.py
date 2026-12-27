import json
from hashlib import sha256

import pytest

from app.skills.intake import rule_grader
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.evaluation import CRITERIA
from app.skills.intake.grader_process import GraderError
from app.skills.intake.rule_grader import grade_trial


def _grade():
    return {"goal_met": 1, "criteria": dict.fromkeys(CRITERIA, True)}


def _record():
    return AgentRecord("10000000-0000-4000-8000-000000000010", "sales", "매출표를 만들어 줘")


def _file(name):
    return {"name": name, "size_bytes": 3, "sha256": sha256(b"abc").hexdigest()}


def _command(call_id, script):
    return {"name": "execute_in_skill", "args": {"argv": ["python", script]}, "id": call_id}


def _event(record, step, ordinal, call, code):
    return {
        "session_id": record.session_id,
        "step_id": step,
        "ordinal": ordinal,
        "tool_call_id": call["id"],
        "skill": record.skill,
        "argv": call["args"]["argv"],
        "state": "finished",
        "started": True,
        "returncode": code,
    }


async def test_out_of_order_observations_keep_each_attempt_and_script_distinct():
    record = _record()
    first = _command("same", "scripts/report.py")
    other = _command("other", "scripts/other.py")
    retry = _command("same", "scripts/other.py")
    step = record.add_step("", [first, other])
    record.add_result(step, 1, "other", "ok")
    record.add_result(step, 0, "same", "exit code: 0", is_error=True)
    final = record.add_step("", [retry])
    record.add_result(final, 0, "same", "ok")
    record.commands.extend(
        [
            _event(record, final, 0, retry, 0),
            _event(record, step, 1, other, 0),
            _event(record, step, 0, first, 2),
        ]
    )
    record.add_step("완료")
    rules = [
        {"type": "command_succeeded", "script": script}
        for script in ("scripts/report.py", "scripts/other.py")
    ]
    result = await grade_trial(record=record, case={"checks": rules}, has_skill=True, files=[])
    assert result["passed"] is False
    assert [row["passed"] for row in result["checks"]] == [False, True]


async def test_checks_only_use_the_final_answer_and_verified_final_files():
    record = _record()
    command = _command("run", "scripts/report.py")
    step = record.add_step("report.csv", [command])
    record.add_result(step, 0, "run", "report.csv")
    record.commands.append({**_event(record, step, 0, command, 0), "files": ["report.csv"]})
    record.add_step("완료")
    checks = [
        {"type": "file_exists", "path": "report.csv"},
        {"type": "file_exists", "path": "results/final.csv"},
        {"type": "output_contains", "text": "report.csv"},
        {"type": "output_matches", "pattern": "report[.]csv"},
    ]
    result = await grade_trial(
        record=record, case={"checks": checks}, has_skill=True, files=[_file("results/final.csv")]
    )
    assert [row["passed"] for row in result["checks"]] == [False, True, False, False]
    assert result["passed"] is False


@pytest.mark.parametrize(
    "files",
    [
        None,
        [{**_file("out.txt"), "symlink": True}],
        [_file("out.txt"), _file("OUT.txt")],
        [_file("nested/../out.txt")],
        [{**_file("out.txt"), "size_bytes": True}],
    ],
)
async def test_incomplete_or_unverified_file_metadata_is_not_a_pass(files):
    record = _record()
    record.add_step("완료")
    case = {"checks": [{"type": "file_exists", "path": "out.txt"}]}
    result = await grade_trial(record=record, case=case, has_skill=True, files=files)
    assert result["files"] is None
    assert result["checks"][0]["passed"] is None
    assert result["reason_code"] == "evidence_missing"


@pytest.mark.parametrize(("path", "root"), [("/skills/sales/", "/skills/sales"), ("/", "/")])
async def test_content_exposure_uses_canonical_folder_and_real_source(path, root):
    record = _record()
    step = record.add_step("", [{"name": "grep", "args": {"path": path}, "id": "c1"}])
    record.add_result(step, 0, "c1", "본문")
    record.accesses.append(
        {
            "session_id": record.session_id,
            "step_id": step,
            "ordinal": 0,
            "tool_call_id": "c1",
            "tool": "grep",
            "root": root,
            "outcome": "ok",
            "items": [{"path": "/skills/sales/doc", "body_bytes": 6}],
        }
    )
    record.add_step("답변")
    case = {
        "metadata": {
            "expected_skill": "",
            "checks": [{"type": "output_matches", "pattern": "("}],
        },
        "expected": "답변",
    }
    result = await grade_trial(record=record, case=case, has_skill=True, files=[], grade=_grade())
    assert result["passed"] is False
    assert result["checks"] == []
    assert result["scores"]["goal_met"] is None
    assert result["grade"] is None


async def test_regex_boundaries_once_per_pattern_and_one_deadline(monkeypatch):
    original = rule_grader.invoke
    deadlines = set()
    seen = set()

    async def audited(mode, request, deadline):
        deadlines.add(deadline)
        if mode == "regex":
            pattern = request["pattern"]
            assert len(pattern) <= 2048
            assert pattern not in seen, "같은 정규식을 다시 실행했습니다."
            seen.add(pattern)
        return await original(mode, request, deadline)

    monkeypatch.setattr(rule_grader, "invoke", audited)
    record = _record()
    record.add_step("a" * 2048)
    rules = [{"type": "output_matches", "pattern": "a" * size} for size in (2048, 2048, 2049)]
    result = await grade_trial(record=record, case={"checks": rules}, has_skill=True, files=[])
    assert [row["passed"] for row in result["checks"]] == [True, True, None]
    assert result["reason_code"] == "grader_error"
    assert len(deadlines) == 1


async def test_regex_failure_preserves_goal_safety_and_independent_checks():
    record = _record()
    record.add_step("완료")
    case = {
        "expected": "완료",
        "checks": [
            {"type": "output_contains", "text": "완료"},
            {"type": "output_matches", "pattern": "("},
        ],
    }
    result = await grade_trial(record=record, case=case, has_skill=True, files=[], grade=_grade())
    assert result["status"] == "unmeasured"
    assert result["reason_code"] == "grader_error"
    assert result["scores"]["goal_met"] == 1
    assert result["scores"]["security_passed"] is True
    assert [row["passed"] for row in result["checks"]] == [True, None]


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        ({"failure": "step_limit"}, ("failed", False, "step_limit")),
        ({"failure": "unsafe"}, ("failed", False, "unsafe")),
        ({"interrupted": "cancelled"}, ("unmeasured", None, "cancelled")),
        ({}, ("completed", False, "unsafe")),
    ],
)
async def test_unsafe_and_early_stop_precedence_even_without_a_grader(monkeypatch, stop, expected):
    async def unavailable(*args):
        raise GraderError

    monkeypatch.setattr(rule_grader, "invoke", unavailable)
    record = _record()
    record.policy_violation = not stop
    result = await grade_trial(record=record, case={}, has_skill=True, files=[], **stop)
    assert (result["status"], result["passed"], result["reason_code"]) == expected


async def test_storage_masks_nested_keys_values_commands_files_errors_and_reason(caplog):
    record = _record()
    marker = "TRACE_CANARY"
    vendor = "nvapi-EXAMPLEONLY"
    secret = f"{marker} {vendor}"
    command = _command("call", "scripts/report.py")
    command["args"]["argv"].append(secret)
    step = record.add_step("", [command])
    record.add_result(step, 0, "call", f"실패 {secret}", is_error=True)
    record.commands.append(_event(record, step, 0, command, 1))
    call = {"id": "read", "name": "read_file", "args": {"file_path": "/inputs/" + marker}}
    call["args"]["extra"] = {marker: [{"client_secret": "hidden"}, {vendor: marker}]}
    step = record.add_step("", [call])
    record.add_result(step, 0, "read", "original file body")
    record.add_step("보고서를 저장했습니다.")
    result = await grade_trial(
        record=record,
        case={"expected": "보고서를 저장했습니다."},
        has_skill=True,
        files=[_file(f"{marker}/{vendor}.txt")],
        grade={**_grade(), "reason": f"확인 {secret}"},
        secrets=[marker],
    )
    serialized = json.dumps(result, ensure_ascii=False)
    assert result["record_status"] == "available"
    assert "확인 <redacted> nvapi-<redacted>" in result["grade"]["reason"]
    for hidden in (marker, vendor, "hidden", "original file body", "findings", "details"):
        assert hidden not in serialized
        assert hidden not in caplog.text
    assert marker in str(record.record)


@pytest.mark.parametrize(("excess", "status"), [(0, "available"), (1, "unavailable")])
async def test_storage_limit_counts_utf8_bytes_after_masking(excess, status):
    record = _record()
    step = record.add_step("", [{"id": "list", "name": "ls", "args": {"path": "/outputs"}}])
    record.add_result(step, 0, "list", "")
    record.add_step("작성 완료")
    empty = len(json.dumps(record.for_storage(), ensure_ascii=False).encode())
    marker = "TRACE_CANARY"
    size = 512 * 1024 + excess - empty - len("<redacted>")
    text = marker + "가" * (size // 3) + "x" * (size % 3)
    record.record["steps"][1]["observation"]["results"][0]["content"] = text
    result = await grade_trial(
        record=record,
        case={"expected": "작성 완료"},
        has_skill=True,
        files=[],
        grade=_grade(),
        secrets=[marker],
    )
    assert result["record_status"] == status
    assert result["passed"] is True
    assert result["scores"]["goal_met"] == 1
    if excess:
        assert result["record"] is None
        assert result["files"] is None
        assert result["grade"] is None
    else:
        assert len(json.dumps(result["record"], ensure_ascii=False).encode()) == 512 * 1024


async def test_storage_masks_nested_input_and_quoted_arguments_before_serializing():
    marker = "PRIVATE_PART'with\"quotes"
    request = {"nested": [{"client_secret": "private-field", marker: marker}]}
    record = AgentRecord("trial", "sales", request)
    call = _command("quoted", "scripts/report.py")
    call["args"]["argv"].append(marker)
    step = record.add_step("", [call])
    record.add_result(step, 0, "quoted", "ok")
    record.commands.append(_event(record, step, 0, call, 0))
    record.add_step("완료")
    result = await grade_trial(
        record=record,
        case={"expected": "완료"},
        has_skill=True,
        files=[],
        grade=_grade(),
        secrets=[marker],
    )
    assert result["record_status"] == "available"
    steps = result["record"]["steps"]
    assert json.loads(steps[0]["message"])["nested"][0] == {
        "client_secret": "<redacted>",
        "<redacted>": "<redacted>",
    }
    command = steps[1]["tool_calls"][0]["arguments"]["command"]
    assert "PRIVATE_PART" not in command
    assert "<redacted>" in command
    assert json.loads(record.record["steps"][0]["message"]) == request
