"""scripts/ci_watch.py keeps one issue per workflow in step with the newest results on main."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest

from tests.project_gate_wave_support import load_module

watch = load_module("ci_watch")
BOT = "github-actions[bot]"
REPOSITORY = {"full_name": "owner/moldy"}
CI, NIGHTLY = 11, 22
TIME_LIMIT = "The job has exceeded the maximum execution time of 45m0s"
NEXT_PUSH = "Canceling since a higher priority waiting request for ci-refs/heads/main exists"
PERSON = "The run was canceled by @someone."


class GitHub:
    """Keep runs and issues like GitHub does; a run in `unlisted` ended a moment ago."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.jobs: dict[int, list[dict[str, Any]]] = {}
        self.annotations: dict[int, list[str]] = {}
        self.unlisted: set[int] = set()
        self.issues: list[dict[str, Any]] = []
        self.comments: list[tuple[int, str]] = []
        self.writes = 0

    def add_run(self, conclusion: str | None, *failed: str, **changes: Any) -> int:
        number = len(self.runs) + 1
        self.runs.append(
            {
                "id": number,
                "run_number": number,
                "workflow_id": CI,
                "name": "CI",
                "event": "push",
                "head_branch": "main",
                "head_repository": REPOSITORY,
                "repository": REPOSITORY,
                "status": "completed",
                "conclusion": conclusion,
                "created_at": f"2026-12-{number:02}T18:17:00Z",
                "html_url": f"https://github.test/runs/{number}",
                **changes,
            }
        )
        self.jobs[number] = [
            {
                "id": number * 10 + place,
                "name": name,
                "conclusion": "failure" if name in failed else "success",
                "html_url": f"https://github.test/runs/{number}/{name.split()[0]}",
            }
            for place, name in enumerate(("lint", "backend-unit (1)", "backend"))
        ]
        return number

    def add_stopped_run(self, reason: str, *failed: str) -> int:
        """Add a run that ended while a shard was running. Its warnings hide the reason."""
        number = self.add_run("cancelled", *failed)
        shard = self.jobs[number][1]
        shard["conclusion"] = "cancelled"
        self.annotations[shard["id"]] = ["unused variable"] * 40 + [reason]
        return number

    def add_issue(self, login: str, body: str) -> dict[str, Any]:
        issue = {"number": len(self.issues) + 1, "user": {"login": login}, "body": body}
        self.issues.append(issue | {"title": "", "state": "open"})
        return self.issues[-1]

    def __call__(self, method: str, path: str, payload: dict[str, str] | None = None) -> Any:
        route, _, query = path.partition("?")
        match method, route.split("/"):
            case "GET", ["actions", "runs", run]:
                return self.runs[int(run) - 1]
            case "GET", ["actions", "runs", run, "jobs"]:
                return {"jobs": self.jobs[int(run)]}
            case "GET", ["check-runs", job, "annotations"]:
                page = int(parse_qs(query).get("per_page", ["30"])[0])
                return [{"message": text} for text in self.annotations.get(int(job), [])[:page]]
            case "GET", ["actions", "workflows", workflow, "runs"]:
                asked = parse_qs(query)
                listed = [
                    run
                    for run in reversed(self.runs)
                    if run["workflow_id"] == int(workflow)
                    and [run["head_branch"]] == asked["branch"]
                    and [run["status"]] == asked["status"]
                    and run["id"] not in self.unlisted
                ]
                return {"workflow_runs": listed}
            case "GET", ["issues"]:
                asked = parse_qs(query)
                assert asked["creator"] == [BOT]
                return [issue for issue in self.issues if [issue["state"]] == asked["state"]]
        assert payload is not None
        self.writes += 1
        match method, route.split("/"):
            case "POST", ["issues"]:
                self.add_issue(BOT, "").update(payload)
            case "PATCH", ["issues", number]:
                self.issues[int(number) - 1].update(payload)
            case "POST", ["issues", number, "comments"]:
                self.comments.append((int(number), payload["body"]))
            case _:
                raise AssertionError(f"unexpected call: {method} {path}")
        return {}


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(watch, "gh", fake)
    return fake


def _rows(issue: dict[str, Any]) -> list[str]:
    return [line for line in issue["body"].splitlines() if line.startswith("- ")]


def test_one_issue_follows_the_failures_until_main_passes(github: GitHub) -> None:
    github.add_run("failure", "lint")
    github.add_run("success")
    first = github.add_run("failure", "backend-unit (1)", "backend")
    watch.main(str(first))

    (issue,) = github.issues
    row = (
        "- [2026-12-04 03:17](https://github.test/runs/3) "
        "[backend-unit (1)](https://github.test/runs/3/backend-unit)"
    )
    assert _rows(issue) == [row]
    assert "gh run view 3 --log-failed" in issue["body"]

    cancelled = github.add_run("cancelled", "lint")
    for run in (first, cancelled):
        watch.main(str(run))
    assert github.writes == 1

    second = github.add_run("timed_out", "lint")
    github.jobs[second][0]["conclusion"] = "timed_out"
    watch.main(str(second))
    assert github.issues == [issue]
    assert _rows(issue) == [
        "- [2026-12-06 03:17](https://github.test/runs/5) [lint](https://github.test/runs/5/lint)",
        row,
    ]

    passed = github.add_run("success")
    watch.main(str(passed))
    assert issue["state"] == "closed"
    ((number, comment),) = github.comments
    assert number == issue["number"]
    assert "https://github.test/runs/6" in comment

    writes = github.writes
    watch.main(str(passed))
    assert github.writes == writes


@pytest.mark.parametrize(
    "elsewhere",
    [
        pytest.param({"event": "pull_request"}, id="pull request"),
        pytest.param({"head_repository": {"full_name": "fork/moldy"}}, id="other repository"),
        pytest.param({"event": "pull_request", "head_repository": None}, id="deleted fork"),
        pytest.param({"event": "workflow_dispatch", "head_branch": "topic"}, id="other branch"),
    ],
)
def test_runs_that_did_not_come_from_main_are_ignored(
    github: GitHub, elsewhere: dict[str, Any]
) -> None:
    github.add_run("success")
    watch.main(str(github.add_run("failure", "lint", **elsewhere)))
    assert github.writes == 0

    watch.main(str(github.add_run("failure", "lint")))
    watch.main(str(github.add_run("success", **elsewhere)))
    assert [issue["state"] for issue in github.issues] == ["open"]


def test_a_run_that_github_does_not_list_yet_counts(github: GitHub) -> None:
    github.add_run("success")
    run = github.add_run("failure", "lint")
    github.unlisted.add(run)

    watch.main(str(run))

    assert len(github.issues) == 1


def test_issues_of_people_and_of_other_workflows_stay_as_they_are(github: GitHub) -> None:
    watch.main(str(github.add_run("failure", "lint")))
    nightly = {"workflow_id": NIGHTLY, "name": "Nightly", "event": "schedule"}
    watch.main(str(github.add_run("failure", "lint", **nightly)))
    ours, other = github.issues
    copied = github.add_issue("someone", ours["body"])

    watch.main(str(github.add_run("success")))

    assert [issue["state"] for issue in (ours, other, copied)] == ["closed", "open", "open"]


def test_a_merge_does_not_settle_a_failure_of_the_night(github: GitHub) -> None:
    def ended(conclusion: str, event: str) -> int:
        run = github.add_run(conclusion, "lint", workflow_id=NIGHTLY, event=event)
        watch.main(str(run))
        return run

    failed = ended("failure", "schedule")
    ended("success", "push")
    assert [issue["state"] for issue in github.issues] == ["open"]
    assert f"gh run view {failed} --log-failed" in github.issues[0]["body"]

    ended("success", "schedule")
    assert [issue["state"] for issue in github.issues] == ["closed"]


@pytest.mark.parametrize(
    ("failed", "passed"),
    [
        (["schedule", "push"], ["workflow_dispatch"]),
        (["workflow_dispatch"], ["schedule", "push"]),
    ],
)
def test_a_run_by_hand_has_the_jobs_of_a_merge_and_of_the_night(
    github: GitHub, failed: list[str], passed: list[str]
) -> None:
    for event in failed:
        watch.main(str(github.add_run("failure", "lint", event=event)))
    for event in passed:
        assert [issue["state"] for issue in github.issues] == ["open"]
        watch.main(str(github.add_run("success", event=event)))
    assert [issue["state"] for issue in github.issues] == ["closed"]


def test_a_job_that_reached_its_time_limit_is_a_failure(github: GitHub) -> None:
    github.add_run("success")
    watch.main(str(github.add_stopped_run(TIME_LIMIT, "backend")))

    (issue,) = github.issues
    assert _rows(issue) == [
        "- [2026-12-03 03:17](https://github.test/runs/2) "
        "[backend-unit (1)](https://github.test/runs/2/backend-unit) (제한 시간 초과)"
    ]

    watch.main(str(github.add_run("success")))
    assert issue["state"] == "closed"


@pytest.mark.parametrize("reason", [NEXT_PUSH, PERSON])
def test_a_run_cancelled_on_purpose_opens_no_issue_even_after_a_failed_job(
    github: GitHub, reason: str
) -> None:
    github.add_run("success")
    watch.main(str(github.add_stopped_run(reason, "lint")))
    assert github.writes == 0


def test_a_cancelled_run_never_counts_as_the_one_that_passed(github: GitHub) -> None:
    failed = github.add_run("failure", "lint")
    watch.main(str(failed))

    github.runs[failed - 1]["conclusion"] = "cancelled"
    watch.main(str(failed))
    assert [issue["state"] for issue in github.issues] == ["open"]

    passed = github.add_run("success")
    github.add_stopped_run(NEXT_PUSH)
    watch.main(str(passed))
    assert [issue["state"] for issue in github.issues] == ["closed"]
    assert f"https://github.test/runs/{passed})" in github.comments[0][1]


def test_a_failure_without_a_failed_test_job_is_still_explained(github: GitHub) -> None:
    github.add_run("failure", "backend")
    broken = github.add_run("startup_failure")
    github.jobs[broken] = []

    watch.main(str(broken))

    assert _rows(github.issues[0]) == [
        "- [2026-12-03 03:17](https://github.test/runs/2) 시작하지 못했습니다",
        "- [2026-12-02 03:17](https://github.test/runs/1) "
        "[backend](https://github.test/runs/1/backend)",
    ]


def test_a_text_reaches_github_as_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "gh").write_text('#!/bin/sh\necho "$*" > call\ncat > payload\necho "{}"\n')
    (tmp_path / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)

    watch.gh("POST", "issues", {"title": "main 실패: CI"})

    call = (tmp_path / "call").read_text()
    assert call == "api --method POST repos/{owner}/{repo}/issues --input -\n"
    assert json.loads((tmp_path / "payload").read_text()) == {"title": "main 실패: CI"}
