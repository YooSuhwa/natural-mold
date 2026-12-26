"""Keep the model responses real. Only the command's outputs and billing headers are synthetic."""

from uuid import uuid4

import pytest

from app.config import settings
from tests.llm_contract.skill_cases import jobs
from tests.llm_contract.skill_replay import expected_output, open_workspace, replay

CASES = [
    pytest.param(job, scenario, id=f"{job.slug}-{scenario}")
    for scenario in ("without_skill", "with_skill", "wrong")
    for job in jobs("wrong" if scenario == "wrong" else "standard")
]


@pytest.mark.parametrize(("job", "scenario"), CASES)
async def test_replay_skill_from_selection_to_grade(monkeypatch, tmp_path, job, scenario):
    monkeypatch.setattr(settings, "data_root", tmp_path)
    workspace = open_workspace(job, scenario, run_id=uuid4(), trial_id=uuid4())

    async def synthetic_command(argv):
        assert scenario != "without_skill"
        workspace.replace_outputs({job.destination: expected_output(job, scenario)})
        return {"argv": argv, "skill": job.slug, "state": "finished", "returncode": 0}

    try:
        await replay(monkeypatch, job, scenario, workspace, synthetic_command)
    finally:
        workspace.close()
