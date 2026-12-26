import os
import re
from dataclasses import replace
from pathlib import Path

import pytest
from opensandbox import SandboxManager
from opensandbox.exceptions import SandboxApiException
from sqlalchemy import select

from app.agent_runtime import skill_sandbox
from app.agent_runtime.skill_executor import execute_evaluation_command
from app.config import settings
from app.models.audit_event import AuditEvent
from tests.evaluation_command_trial import CommandTrial
from tests.llm_contract.skill_cases import Job, jobs
from tests.llm_contract.skill_replay import expected_output, open_workspace, replay
from tests.sqlite_test_engine import TestSession

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GOAL_SANDBOX_TEST") != "1", reason="needs an isolated OpenSandbox server"
)


async def check_cleanup(trial: CommandTrial, with_skill: bool) -> None:
    assert not trial.pending
    assert bool(trial.observations) is with_skill
    removed = {sandbox_id for sandbox_id in trial.removed.values() if sandbox_id}
    assert removed == {entry["sandbox_id"] for entry in trial.observations}
    async with TestSession() as db:
        events = await db.scalars(
            select(AuditEvent).filter_by(
                run_id=str(trial.run_id), action="skill_security.sandbox_run"
            )
        )
        audited = set()
        for event in events:
            assert event.outcome == "success"
            details = event.event_metadata
            assert details and details["trial_id"] == str(trial.trial_id)
            assert details["kind"] == "skill_evaluation.agent" and details["exit_code"] == 0
            audited.add(details["sandbox_id"])
        assert audited == removed
    if removed:
        async with await SandboxManager.create(skill_sandbox.connection_config(30)) as manager:
            for sandbox_id in removed:
                with pytest.raises(SandboxApiException) as missing:
                    await manager.get_sandbox_info(sandbox_id)
                assert missing.value.status_code == 404


@pytest.mark.parametrize(
    ("job", "scenario"),
    [
        pytest.param(job, scenario, id=f"{job.slug}-{scenario}")
        for scenario in ("without_skill", "with_skill", "wrong")
        for job in jobs("wrong" if scenario == "wrong" else "standard")
    ],
)
async def test_recorded_model_with_real_evaluation_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: Job, scenario: str
) -> None:
    assert re.fullmatch(r"moldy-sandbox-test-[0-9a-f]{16}", os.environ["COMPOSE_PROJECT_NAME"])
    assert settings.skill_sandbox_domain.startswith("127.0.0.1:")
    assert settings.skill_sandbox_enabled and settings.skill_sandbox_use_server_proxy
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    trial = CommandTrial(tmp_path, monkeypatch)
    workspace = open_workspace(job, scenario, run_id=trial.run_id, trial_id=trial.trial_id)
    with_skill = scenario != "without_skill"
    try:
        trial.skill = workspace.skill
        descriptor = replace(trial.descriptor, slug=job.slug, name=job.slug, description=job.task)
        trial.ctx.descriptors = {job.slug: descriptor} if with_skill else {}

        async def execute(argv: list[str]) -> dict:
            assert with_skill
            engine = "python" if job.script.endswith(".py") else "node"
            assert argv == [engine, f"scripts/{job.script}"]
            assert not workspace.outputs
            result = await execute_evaluation_command(trial.ctx, workspace, trial.hooks, argv)
            assert result["started"] and result["state"] == "finished" and result["returncode"] == 0
            assert result["sandbox_id"] in trial.removed.values()
            assert workspace.outputs == {job.destination: expected_output(job, scenario)}
            return result

        grade = await replay(monkeypatch, job, scenario, workspace, execute)
        assert grade["passed"] is (scenario != "wrong")
    finally:
        workspace.close()
        for key, sandbox_id in trial.pending.items():
            assert await skill_sandbox.cleanup_evaluation_sandbox(
                trial.run_id, trial.trial_id, key, sandbox_id
            )
    assert not (tmp_path / "skill-evaluation-runs" / str(trial.run_id)).exists()
    await check_cleanup(trial, with_skill)
