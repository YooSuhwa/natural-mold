"""Project propagation contract for isolated E2E resource provisioning."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import e2e_test_runner as runner
from e2e_runner_contract import Lane, Project
from e2e_runner_runtime import ProvisioningError

from tests.test_e2e_runner_lifecycle import isolate_runner_ports


def test_scripted_capture_project_reaches_resource_provisioning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given a capture project, when the runner starts, then provisioning receives it."""
    observed: list[tuple[Lane, Project]] = []
    monkeypatch.setattr(runner, "assert_pinned_node", lambda: None)
    isolate_runner_ports(monkeypatch, tmp_path)

    def observe_project(lane: Lane, project: Project) -> None:
        observed.append((lane, project))
        raise ProvisioningError(
            "stop_after_project_observation",
            runner.empty_cleanup(),
            runner.initial_ownership(),
        )

    monkeypatch.setattr(runner, "provision_resources", observe_project)

    manifest, exit_code = runner._run("scripted", "scripted-capture", ())

    assert exit_code == 1
    assert manifest["failure_reason"] == "provisioning_failed"
    assert observed == [("scripted", "scripted-capture")]
