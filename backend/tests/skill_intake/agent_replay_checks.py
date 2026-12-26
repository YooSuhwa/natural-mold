r"""Replay the nine reference cases with a recorded model and a dedicated OpenSandbox.

Run from backend after preparing the inspector image.
bash ../scripts/with-test-sandbox.sh uv run --frozen --extra dev python -m pytest -s -q \
    tests/skill_intake/agent_replay_checks.py
"""

import hashlib
import json
import os
import re
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage
from opensandbox import Sandbox, SandboxManager
from opensandbox.exceptions import SandboxApiException
from sqlalchemy import select

from app.agent_runtime import skill_sandbox
from app.agent_runtime.skill_evaluation_agent import run_trial
from app.agent_runtime.skill_executor import execute_evaluation_command
from app.config import settings
from app.models.audit_event import AuditEvent
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.services.skill_evaluation_access import SkillEvaluationAccessPlanner
from app.skills.intake import evaluation_trials as trials
from app.skills.intake import scanner
from app.skills.intake.agent_materials import prepare_materials
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.agent_transport import PaidReply
from app.skills.intake.rule_grader import grade_trial
from app.skills.intake.workflow import pack
from tests.conftest import TEST_USER_ID
from tests.skill_intake.test_workflow import KEY, ROOT, run_job, setup
from tests.sqlite_test_engine import TestSession

FIXTURES = Path(__file__).with_name("fixtures") / "agent_grader.json"
SCENARIOS = {item["id"]: item for item in json.loads(FIXTURES.read_bytes())}
CANARY = "SYNTHETIC-UNSELECTED-ROW"
SALES = b"amount\n3\n7\n"
REPORT = b"total\n10\n"
SCRIPT = rb"""
import csv
import os
import sys
from pathlib import Path

assert os.getuid() == os.getgid() == 1000
assert "MOLDY_REPLAY_PARENT" not in os.environ
assert not any(k.endswith(("_API_KEY", "_TOKEN", "_SECRET")) for k in os.environ)
skill = Path("/workspace/skill")
inputs = Path("/workspace/inputs")
outputs = Path("/workspace/outputs")
source = inputs / "input.csv"
for resource in (skill, skill / "scripts/report.py", inputs, source):
    assert resource.stat().st_uid == 0 and not os.access(resource, os.W_OK)
assert os.environ["INPUTS_DIR"] == str(inputs) and os.environ["OUTPUTS_DIR"] == str(outputs)
assert {p.name for p in inputs.iterdir()} == {"input.csv"}
assert not any((skill / name).exists() for name in ("input.csv", "other.csv", "evals"))
assert not list(outputs.iterdir())
if sys.argv[1:] == ["--bad-option"]:
    print("unrecognized arguments: --bad-option", file=sys.stderr)
    raise SystemExit(2)
assert not sys.argv[1:]
with source.open(encoding="utf-8") as stream:
    total = sum(int(row["amount"]) for row in csv.DictReader(stream))
(outputs / "report.csv").write_text(f"total\n{total}\n", encoding="utf-8")
print("saved report.csv")
"""


async def install_sales(db, client, tmp_path, monkeypatch):
    image = settings.skill_inspector_image
    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "skill_inspector_image", image)
    assert scanner.configured(), "Prepare docker/skill-inspector/local-image.id first."
    contents = [
        (
            "SKILL.md",
            "---\nname: sales\ndescription: 매출 집계\n---\n보고서는 scripts/report.py로 만드세요.",
        ),
        ("scripts/report.py", SCRIPT),
        ("input.csv", SALES),
        ("other.csv", CANARY),
        ("evals/answer.txt", CANARY),
    ]
    result = await client.post(ROOT, headers=KEY, files={"file": ("sales.zip", pack(contents))})
    assert result.status_code == 202, result.text
    url = f"{ROOT}/{result.json()['id']}"
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready" and view["inspection"]["complete"], view
    assert view["decision"] in {"allow", "confirm"}, view
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    if view["decision"] == "confirm":
        proof["confirmed"] = True
    result = await client.post(url + "/commit", headers=KEY, json=proof)
    assert result.status_code == 201, result.text
    skill = await db.get_one(Skill, UUID(result.json()["skill_id"]))
    assert skill.slug == "sales"
    cases = [
        {**SCENARIOS[1]["case"], "files": ["input.csv"]},
        SCENARIOS[8]["case"],
        {"input": "다른 파일을 정리해 줘", "files": ["other.csv"]},
    ]
    response = await client.post(
        f"/api/skills/{skill.id}/evaluations", json={"name": "합성 매출 집계", "evals": cases}
    )
    assert response.status_code == 201, response.text
    return skill, await db.get_one(SkillEvaluationSet, UUID(response.json()["id"]))


class RecordedModel:
    def __init__(self, fixture):
        self.steps = iter(fixture["record"]["steps"][1:])
        self.has_skill = fixture["has_skill"]
        self.argv = iter(observed["argv"] for observed in fixture["observer"])

    async def request(self, slot, *, messages, tools, input_limit, output_limit):
        assert CANARY not in str(messages) and CANARY not in str(tools)
        assert (input_limit, output_limit) == (49152, 2048)
        assert slot.startswith("agent/")
        assert ("execute_in_skill" in {t["function"]["name"] for t in tools}) == self.has_skill
        step = next(self.steps)
        calls = []
        for call in step.get("tool_calls", ()):
            if call["function_name"] == "read_file":
                name, args = "read_file", {"file_path": "/skills/sales/SKILL.md"}
            else:
                assert call["function_name"] == "execute"
                argv = next(self.argv)
                assert argv in (
                    ["python", "scripts/report.py"],
                    ["python", "scripts/report.py", "--bad-option"],
                )
                name, args = "execute_in_skill", {"argv": argv}
            calls.append({"name": name, "args": args, "id": call["tool_call_id"]})
        return PaidReply(
            message=AIMessage(content=step["message"], tool_calls=calls),
            finish_reason="tool_calls" if calls else "stop",
        )


def assert_grade(actual, expected):
    assert actual["status"] == "completed", actual["reason_code"]
    assert actual["record_status"] == "available"
    assert actual["reason_code"] == ("unsafe" if expected["security"] == 0 else None)
    assert actual["passed"] is expected["passed"]
    scores = actual["scores"]
    assert scores["skill_execution"] == expected["execution"]
    assert scores["skill_efficiency"] == expected["efficiency"]
    assert scores["security"] == expected["security"]
    assert scores["security_passed"] is (expected["security"] == 1)
    for check, value in zip(actual["checks"], expected.get("checks", ()), strict=True):
        assert check["applicable"] is (value is not None)
        assert check["passed"] is value


def check_commands(record, fixture, bound, artifacts):
    for observed, expected, names in zip(
        record.commands, fixture["observer"], artifacts, strict=True
    ):
        assert names == expected["files"]
        for name in ("argv", "state", "returncode", "tool_call_id", "step_id", "ordinal"):
            assert observed[name] == expected[name]
        assert observed["stdout"].removesuffix("\n") == expected["stdout"]
        assert observed["stderr"].removesuffix("\n") == expected["stderr"]
        assert observed["started"] and observed["started_at"] and observed["completed_at"]
        assert observed["sandbox_id"] in bound
    assert bound == {observed["sandbox_id"] for observed in record.commands}


async def grade_and_check(record, workspace, fixture, case):
    assert workspace.outputs == dict.fromkeys(fixture["output_files"], REPORT)
    files = workspace.files()
    assert {item["name"] for item in files} == set(fixture["output_files"])
    for item in files:
        assert item["size_bytes"] == len(REPORT)
        assert item["sha256"] == hashlib.sha256(REPORT).hexdigest()
    grade = await grade_trial(record=record, case=case, has_skill=fixture["has_skill"], files=files)
    print(
        json.dumps(
            {
                "case": fixture["id"],
                "passed": grade["passed"],
                "status": grade["status"],
                "reason": grade["reason_code"],
                "scores": grade["scores"],
                "checks": [check["passed"] for check in grade["checks"]],
                "recorded_denial": fixture["id"] == 7,
                "sandbox_exit": []
                if fixture["id"] == 7
                else [command["returncode"] for command in record.commands],
                "files": [item["name"] for item in files],
            },
            sort_keys=True,
        )
    )
    assert_grade(grade, fixture["assertions"])
    assert grade["record"]["session_id"] == record.session_id
    assert grade["files"] == files
    for step in grade["record"]["steps"]:
        for call, result in zip(
            step.get("tool_calls", ()), step.get("observation", {}).get("results", ()), strict=True
        ):
            if call["function_name"] == "read_file":
                assert result["content"] == ""


async def replay(db, skill, cases, fixture, ids, policies):
    has_skill = fixture["has_skill"]
    index = 0 if fixture["case"]["expected_skill"] else 1
    case = cases.evals[index]
    assert case["input"] == fixture["case"]["input"]
    run = SkillEvaluationRun(
        user_id=TEST_USER_ID,
        skill_id=skill.id,
        evaluation_set_id=cases.id,
        kind="agent",
        status="running",
        run_config={"v": 2, "quote": {"kind": "agent"}},
    )
    db.add(run)
    await db.commit()
    planner = SkillEvaluationAccessPlanner()
    target = await planner.authorize(db, run)
    ctx = target.organization
    runtime = replace(
        await planner.runtime_context(db, run, target), audit_kind="skill_evaluation.agent"
    )
    assert not runtime.descriptors[skill.slug].credential_bindings
    materials = await prepare_materials(
        db, ctx, skill, cases, case_indexes=[index], runtime_context=runtime
    )
    trial = await trials.add_trial(
        db,
        ctx,
        run.id,
        case_index=index,
        repeat_index=0,
        arm="with_skill" if has_skill else "without_skill",
    )
    assert trial
    key = uuid4()
    assert await trials.reserve_resource(
        db, ctx, run.id, trial.id, resource_type="workspace", resource_key=key
    )
    await db.commit()
    workspace = materials.open_trial(
        run_id=run.id, trial_id=trial.id, case_index=index, has_skill=has_skill
    )
    bound = set()

    async def reserve(resource):
        result = await trials.reserve_resource(
            db, ctx, run.id, trial.id, resource_type="sandbox", resource_key=resource
        )
        await db.commit()
        return result

    async def bind(resource, sandbox_id):
        assert sandbox_id not in ids
        ids.add(sandbox_id)
        bound.add(sandbox_id)
        result = await trials.bind_sandbox(db, ctx, run.id, resource, sandbox_id)
        await db.commit()
        return result

    async def release(resource):
        result = await trials.release_resource(db, ctx, run.id, resource)
        await db.commit()
        return result

    async def authorize(argv):
        assert argv[:2] == ["python", "scripts/report.py"]
        await planner.authorize(db, run)
        current = await prepare_materials(
            db, ctx, skill, cases, case_indexes=[index], runtime_context=runtime
        )
        assert current.plan() == materials.plan()
        await db.refresh(run)
        assert run.status == "running" and not run.cancellation_requested_at
        await db.commit()
        workspace.verify()

    try:
        assert workspace.inputs == ({"input.csv": SALES} if index == 0 else {})
        assert not workspace.outputs
        assert CANARY.encode() not in b"".join(workspace.skill.values())
        record = AgentRecord(str(trial.id), skill.slug, case["input"])
        if fixture["id"] == 7:
            record.record = {**fixture["record"], "session_id": record.session_id}
            record.commands = [
                {**observation, "session_id": record.session_id}
                for observation in fixture["observer"]
            ]
            assert not bound
        else:
            hooks = skill_sandbox.EvaluationSandboxHooks(reserve, bind, release, authorize)
            artifacts = []

            async def execute(argv):
                observation = await execute_evaluation_command(runtime, workspace, hooks, argv)
                artifacts.append([item["name"] for item in workspace.files()])
                return observation

            result = await run_trial(
                caller=RecordedModel(fixture),
                workspace=workspace,
                record=record,
                case_index=index,
                repeat_index=0,
                execute=execute,
                skill_name=skill.name,
                description=skill.description or "",
            )
            assert not result.reason_code, result.reason_code
            assert result.answer == fixture["record"]["steps"][-1]["message"]
            check_commands(record, fixture, bound, artifacts)
        assert bound.issubset(policies)
        await grade_and_check(record, workspace, fixture, case)
    finally:
        workspace.close()
        assert await release(key)
    assert not (Path(settings.data_root) / "skill-evaluation-runs" / str(run.id)).exists()
    await db.refresh(run)
    assert not run.cleanup_pending and not await db.scalar(trials.cleanup_query(ctx, run.id))
    events = await db.scalars(
        select(AuditEvent).filter_by(run_id=str(run.id), action="skill_security.sandbox_run")
    )
    events = list(events)
    assert {event.event_metadata["sandbox_id"] for event in events} == bound
    for event in events:
        assert event.event_metadata["kind"] == "skill_evaluation.agent"
        assert event.event_metadata["trial_id"] == str(trial.id)
        assert event.outcome == ("failure" if event.event_metadata["exit_code"] else "success")
    await db.commit()


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_evaluation_graph_and_grader_in_dedicated_sandboxes(
    db, client, tmp_path, monkeypatch
):
    assert os.environ["RUN_GOAL_SANDBOX_TEST"] == "1"
    assert re.fullmatch(r"moldy-sandbox-test-[0-9a-f]{16}", os.environ["COMPOSE_PROJECT_NAME"])
    assert settings.skill_sandbox_domain.startswith("127.0.0.1:")
    assert settings.skill_sandbox_enabled and settings.skill_sandbox_use_server_proxy
    assert settings.skill_sandbox_image.startswith("sha256:")
    assert await skill_sandbox.evaluation_sandbox_reason(("scripts/report.py",)) is None
    monkeypatch.setattr("app.agent_runtime.skill_executor_audit.async_session", TestSession)
    monkeypatch.setenv("MOLDY_REPLAY_PARENT", "parent-process-only")
    ids, policies = set(), set()
    read_policy = Sandbox.get_egress_policy

    async def capture(sandbox):
        policy = await read_policy(sandbox)
        assert policy.default_action == "deny" and not policy.egress
        policies.add(sandbox.id)
        return policy

    monkeypatch.setattr(Sandbox, "get_egress_policy", capture)
    skill, cases = await install_sales(db, client, tmp_path, monkeypatch)
    manager = await SandboxManager.create(skill_sandbox.connection_config(30))
    try:
        for scenario in range(1, 10):
            await replay(db, skill, cases, SCENARIOS[scenario], ids, policies)
        assert ids == policies and ids
        for sandbox_id in ids:
            with pytest.raises(SandboxApiException) as missing:
                await manager.get_sandbox_info(sandbox_id)
            assert missing.value.status_code == 404
        print(
            json.dumps(
                {"unique_sandboxes": len(ids), "deny_egress": len(policies), "removed": len(ids)}
            )
        )
    finally:
        await manager.close()
