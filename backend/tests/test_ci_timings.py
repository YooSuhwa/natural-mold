from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from ci_timings import digest, frontend_rows, postgres_rows, project, unit_rows

NODE = "tests/sample.py::test_name[private-input]"


def test_failed_unit_timings_strip_parameters_output_and_untrusted_fields() -> None:
    phases = {
        "setup": ["gw0", 1, "passed"],
        "call": ["gw0", 5, "failed"],
        "teardown": ["gw0", 2, "passed"],
    }
    raw = {
        "phases": {NODE: phases},
        "selected": [NODE],
        "finished": [NODE],
        "log": "private-output",
    }
    result = project(unit_rows(raw, False), "unit", False, 2)
    assert "private" not in json.dumps(result)
    assert result["files_ns"] == {digest("tests/sample.py"): 8}
    assert result["tests"][digest(NODE)]["failed"] == ["call"]
    assert result["attempt"] == 2 and not result["passed"]
    with pytest.raises(ValueError, match="Inconsistent timing evidence"):
        unit_rows(raw, True)


@pytest.mark.parametrize("finished", [[], [NODE, NODE], ["other"]])
def test_unit_rejects_missing_or_duplicate_receipts(finished: list[str]) -> None:
    phases = {"setup": ["gw1", 1, "skipped"], "teardown": ["gw1", 1, "passed"]}
    data = {"phases": {NODE: phases}, "selected": [NODE]}
    assert unit_rows(dict(data, finished=[NODE]), True)[NODE]["ns"] == 2
    with pytest.raises(ValueError, match="Inconsistent timing evidence"):
        unit_rows(dict(data, finished=finished), True)
    with pytest.raises(ValueError, match="Inconsistent timing evidence"):
        unit_rows(dict(data, phases={NODE: {"setup": ["private", 1, "failed"]}}), False)


def test_postgres_enforces_cleanup_and_counts() -> None:
    elapsed = {NODE: 10}
    receipt = {
        "executed_node_ids": [NODE],
        "selected_node_ids": [NODE],
        "failed_node_ids": [],
        "progress": {
            "node_elapsed_ns": elapsed,
            "active_node_id": None,
            "completed_node_ids": [NODE],
        },
    }
    scenario = {
        "test_receipt": receipt,
        "cleanup_container_removed": True,
        "owned_label_absent": True,
        "port_mapping_removed": True,
        "process_group_stopped": True,
        "cleanup_run_root_removed": True,
        "foreign_containers_observed": False,
        "foreign_containers_preserved": None,
    }
    raw = {"scenarios": [scenario], "status": "passed"}
    assert postgres_rows(raw, True)[NODE]["ns"] == 10
    elapsed.clear()
    with pytest.raises(ValueError, match="Inconsistent timing evidence"):
        postgres_rows(raw, True)
    elapsed[NODE] = 10
    scenario["cleanup_container_removed"] = False
    with pytest.raises(ValueError, match="Inconsistent timing evidence"):
        postgres_rows(raw, False)


def test_vitest_projection_strips_titles_stacks_and_reconciles_count() -> None:
    path = Path(__file__).resolve().parents[2] / "frontend" / "tests" / "example.ts"
    test = {
        "fullName": "private-input",
        "status": "failed",
        "duration": 1.5,
        "failureMessages": ["private-stack"],
    }
    raw = {"testResults": [{"name": str(path), "assertionResults": [test]}], "numTotalTests": 1}
    result = project(frontend_rows(raw, False), "frontend", False, 1)
    assert "private" not in json.dumps(result)
    assert result["files_ns"] == {digest("tests/example.ts"): 1500000}
    with pytest.raises(ValueError, match="Inconsistent timing evidence"):
        frontend_rows(dict(raw, numTotalTests=2), False)
