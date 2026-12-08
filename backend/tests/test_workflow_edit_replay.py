"""Replay the recorded gateway replies against today's prompt, tool schema and scoring."""

import json

import pytest

from app.workflows.ai_edit import propose
from app.workflows.definition import WorkflowDefinition, empty_definition
from evals.workflow_edit import run


@pytest.mark.parametrize("model_name", run.MODELS)
@pytest.mark.parametrize("case", run.CASES, ids=lambda case: case.name)
async def test_workflow_edit_replay(model_name: str, case: run.Case) -> None:
    model = run.gateway_model(model_name, run._load_cache(), [0], set(), replay_only=True)
    base = (
        run._q3() if case.start == "q3" else WorkflowDefinition.model_validate(empty_definition())
    )
    proposal = await propose(base, run.AGENTS, case.request, [], model=model)
    passed, notes = run.score(case, base, proposal)
    recorded = next(
        row
        for row in json.loads((run.HERE / "results.json").read_text())
        if row["model"] == model_name and row["case"] == case.name
    )
    assert (recorded["ok"], recorded["notes"]) == (passed, notes)
    # Preserve individually reviewed misses. A different failure in either case is a regression.
    known = {
        ("gpt-5.4-mini", "ambiguous"): ["kind proposal (expected question)"],
        ("gpt-5.4-mini", "llm_judge"): [f"agents {sorted([run.CLASSIFY, run.WRITE])}"],
    }
    assert passed or notes == known.get((model_name, case.name)), notes
