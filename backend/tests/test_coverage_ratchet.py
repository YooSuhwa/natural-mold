"""Coverage floors go up through a branch and one issue, and never by themselves."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import coverage_ratchet
from check_coverage_baseline import (
    CoverageContractError,
    Metric,
    baseline_source_commit,
    hand_over,
)

from tests.test_coverage_governance import _git

FRONTEND = ("statements", "branches", "functions", "lines")
SAME: dict[str, int] = dict.fromkeys(FRONTEND, 80)


class GitHub:
    def __init__(self) -> None:
        self.pulls: list[dict[str, int]] = []
        self.issues: list[dict[str, Any]] = []
        self.changes: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, payload: dict[str, str] | None = None) -> Any:
        if method == "GET":
            return self.pulls if path.startswith("pulls") else self.issues
        self.changes.append((method, path))
        if method == "POST":
            self.issues.append({"number": 7, "user": {"login": coverage_ratchet.AUTHOR}})
        self.issues[0].update(payload or {})
        return self.issues[0]


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(coverage_ratchet, "gh", fake)
    monkeypatch.setattr("ci_watch.gh", fake)
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/project")
    return fake


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", "origin.git")
    _git(tmp_path, "clone", "-q", "origin.git", "repo")
    _git(repo, "commit", "--allow-empty", "-qm", "initial")
    common = {
        "schema_version": 2,
        "source_commit": _git(repo, "rev-parse", "HEAD"),
        "allowed_drop_points": 0.5,
    }
    floor = {"covered": 80, "total": 100, "minimum_percent": 80.0}
    commands = {
        "backend": "uv run pytest --cov=app --cov-report=json",
        "frontend": "pnpm exec vitest --coverage --run",
    }
    values = {
        "backend": {"metric": "line", **floor},
        "frontend": {"metrics": dict.fromkeys(FRONTEND, floor)},
    }
    for kind, command in commands.items():
        path = repo / kind / "quality/coverage-baseline.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({**common, "measurement_command": command, **values[kind]}))
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "add floors")
    _git(repo, "push", "-q", "origin", "HEAD:main")
    return repo


def _measured(backend: float, frontend: dict[str, int]) -> dict[str, coverage_ratchet.Counts]:
    return {
        "backend": {"line": {"covered": round(backend * 100), "total": 10_000}},
        "frontend": {name: {"covered": value, "total": 100} for name, value in frontend.items()},
    }


def _proposed(repo: Path) -> bool:
    return bool(_git(repo, "ls-remote", "origin", f"refs/heads/{coverage_ratchet.BRANCH}"))


def test_higher_coverage_becomes_one_commit_and_one_issue(repo: Path, github: GitHub) -> None:
    measured = _git(repo, "rev-parse", "HEAD")

    coverage_ratchet.propose(repo, _measured(91.15, SAME))

    _git(repo, "fetch", "-q", "origin")
    branch = f"origin/{coverage_ratchet.BRANCH}"
    assert _git(repo, "log", "--format=%s", f"origin/main..{branch}") == coverage_ratchet.TITLE
    assert "Closes #7" in _git(repo, "log", "-1", "--format=%b", branch)
    assert _git(repo, "diff", "--name-only", "origin/main", branch) == (
        "backend/quality/coverage-baseline.json"
    )
    floor = json.loads((repo / "backend/quality/coverage-baseline.json").read_text())
    assert (floor["covered"], floor["total"], floor["source_commit"]) == (9115, 10_000, measured)
    assert baseline_source_commit(repo / "backend/quality/coverage-baseline.json", "backend")
    assert github.changes == [("POST", "issues")]
    assert "| 백엔드 줄 | 80.00% | 91.15% |" in github.issues[0]["body"]


def test_newer_measurement_replaces_the_proposal(repo: Path, github: GitHub) -> None:
    coverage_ratchet.propose(repo, _measured(90, SAME))
    _git(repo, "checkout", "-q", "--detach", "origin/main")
    _git(repo, "commit", "--allow-empty", "-qm", "more tests")
    _git(repo, "push", "-q", "origin", "HEAD:main")

    coverage_ratchet.propose(repo, _measured(92, SAME))

    _git(repo, "fetch", "-q", "origin")
    branch = f"origin/{coverage_ratchet.BRANCH}"
    assert _git(repo, "rev-list", "--count", f"origin/main..{branch}") == "1"
    assert '"covered": 9200' in _git(
        repo, "show", f"{branch}:backend/quality/coverage-baseline.json"
    )
    assert github.changes == [("POST", "issues"), ("PATCH", "issues/7")]
    assert "| 백엔드 줄 | 80.00% | 92.00% |" in github.issues[0]["body"]


def test_value_below_its_floor_keeps_the_floor(repo: Path, github: GitHub) -> None:
    coverage_ratchet.propose(repo, _measured(79.8, {**SAME, "lines": 85, "branches": 79}))

    path = repo / "frontend/quality/coverage-baseline.json"
    floors = json.loads(path.read_text())["metrics"]
    assert {name: floor["covered"] for name, floor in floors.items()} == {**SAME, "lines": 85}
    assert baseline_source_commit(path, "frontend")
    assert "백엔드" not in github.issues[0]["body"]
    assert "분기" not in github.issues[0]["body"]


@pytest.mark.parametrize("backend", [80.0, 80.09, 60.0])
def test_nothing_is_proposed_without_a_real_rise(
    repo: Path, github: GitHub, backend: float
) -> None:
    coverage_ratchet.propose(repo, _measured(backend, SAME))

    assert not _proposed(repo)
    assert github.changes == []


def test_measurement_of_a_commit_outside_main_is_refused(repo: Path, github: GitHub) -> None:
    _git(repo, "commit", "--allow-empty", "-qm", "not merged")

    with pytest.raises(CoverageContractError, match="it is not on main"):
        coverage_ratchet.propose(repo, _measured(91, SAME))

    assert not _proposed(repo)
    assert github.changes == []


def test_open_pull_request_keeps_the_commit_that_ci_tested(repo: Path, github: GitHub) -> None:
    github.pulls = [{"number": 8}]

    coverage_ratchet.propose(repo, _measured(91, SAME))

    assert not _proposed(repo)
    assert github.changes == []


def test_ratchet_reads_what_the_merged_coverage_hands_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    hand_over({"line": Metric(9115, 10_000, 80.0)})

    name, _, value = output.read_text().partition("=")
    assert (name, json.loads(value)) == ("coverage", _measured(91.15, SAME)["backend"])
