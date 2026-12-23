"""scripts/ci_flake_report.py must count CI runs the way the test and CI plan defines it."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import pytest

from tests.project_gate_wave_support import load_module

ci = load_module("ci_flake_report")
Job = dict[str, Any]


def _job(
    name: str,
    conclusion: str | None = "success",
    *,
    start: float = 1,
    end: float = 20,
    waited: int = 6,
    attempt: int = 1,
    runner: int | None = 9,
) -> Job:
    """Times are minutes after the run was created; the wait is in seconds."""
    return {
        "name": name,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "runner_id": runner,
        "created_at": start - waited / 60,
        "started_at": start,
        "completed_at": end,
    }


class GitHub:
    """Answer the two listings that the report reads, a few runs per page."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.jobs: dict[int, list[Job]] = {}
        self.most_listed = 1000

    def add(
        self,
        event: str,
        created: str,
        jobs: list[Job],
        *,
        tree: str = "",
        conclusion: str = "success",
        status: str = "completed",
        branch: str = "main",
    ) -> None:
        number = len(self.runs) + 1
        moment = datetime.fromisoformat(f"{created}+09:00")
        self.runs.append(
            {
                "id": number,
                "event": event,
                "status": status,
                "conclusion": conclusion,
                "head_branch": branch,
                "head_commit": {"tree_id": tree or f"tree {number}"},
                "created_at": self._utc(moment),
            }
        )
        self.jobs[number] = [
            job
            | {
                field: self._utc(moment + timedelta(minutes=job[field]))
                for field in ("created_at", "started_at", "completed_at")
            }
            for job in jobs
        ]

    @staticmethod
    def _utc(moment: datetime) -> str:
        return f"{moment.astimezone(ci.timezone.utc):%Y-%m-%dT%H:%M:%SZ}"

    def read_pages(self, path: str) -> list[dict[str, Any]]:
        route, _, query = path.partition("?")
        asked = {name: value for name, (value,) in parse_qs(query).items()}
        if route.startswith("runs/"):
            assert asked["filter"] == "all"
            return [{"jobs": self.jobs[int(route.split("/")[1])]}]
        since, until = map(datetime.fromisoformat, asked["created"].split(".."))
        found = [
            run
            for run in self.runs
            if run["event"] == asked["event"] and since <= ci.moment(run["created_at"]) <= until
        ]
        listed = found[: self.most_listed]
        return [
            {"total_count": len(found), "workflow_runs": listed[start : start + 3]}
            for start in range(0, max(len(listed), 1), 3)
        ]


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(ci, "read_pages", fake.read_pages)
    return fake


@pytest.fixture
def show(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    def run(*options: str) -> dict[str, str]:
        monkeypatch.setattr("sys.argv", ["ci_flake_report.py", *options])
        ci.main()
        lines = capsys.readouterr().out.splitlines()
        return dict(line.strip().split(": ", 1) for line in lines if ": " in line)

    return run


SHARDS = [_job("backend-unit (1)"), _job("postgres-shard (1)")]
COLLECTING_FAILED = [_job("backend", "failure"), _job("backend-postgres", "failure")]


@pytest.mark.parametrize(
    ("jobs", "expected"),
    [
        pytest.param([*SHARDS, _job("pr-scripted-smoke", "skipped")], "통과", id="passed"),
        pytest.param([*SHARDS, _job("frontend", "failure")], "실패", id="failed"),
        pytest.param([_job("frontend", "timed_out")], "실패", id="time limit"),
        pytest.param(
            [_job("frontend", "failure"), _job("office", "cancelled")], "실패", id="then cancelled"
        ),
        pytest.param([*SHARDS, *COLLECTING_FAILED], "실패", id="only collecting jobs failed"),
        pytest.param(
            [*SHARDS, *COLLECTING_FAILED, _job("office", "cancelled")],
            "취소",
            id="collecting jobs failed because of the cancellation",
        ),
        pytest.param(
            [_job("backend", "failure"), _job("frontend", "cancelled")],
            "실패",
            id="backend ran the tests itself in older runs",
        ),
        pytest.param(
            [
                _job("backend-unit (1)"),
                _job("backend-postgres", "failure"),
                _job("frontend", "cancelled"),
            ],
            "실패",
            id="only one of the two jobs collects",
        ),
        pytest.param([_job("frontend", "cancelled"), _job("office")], "취소", id="cancelled"),
        pytest.param([_job("frontend", None), _job("office")], "취소", id="no conclusion"),
        pytest.param([], "잡 없음", id="no jobs"),
    ],
)
def test_result_of_a_run(jobs: list[Job], expected: str) -> None:
    assert ci.result(jobs) == expected


def test_numbers_of_a_period(github: GitHub, show: Any) -> None:
    passed = [_job("lint", start=1, end=5), _job("office", start=2, end=20, waited=60)]
    late = [_job("lint", start=1, end=30)]
    passed_when_run_again = [
        _job("office", "cancelled", start=0, end=9, waited=0, runner=0),
        _job("lint", start=3, end=5),
        _job("frontend", "failure", start=3, end=9),
        _job("backend-unit (1)", "failure", start=4, end=7),
        _job("backend", "failure", start=7, end=7.5),
        _job("frontend", attempt=2),
        _job("backend-unit (1)", attempt=2),
    ]
    failed = [_job("frontend", "failure")]
    github.add(
        "pull_request", "2026-12-13T23:59:00", failed, tree="never passed", conclusion="failure"
    )
    github.add("pull_request", "2026-12-14T00:00:00", passed, branch="topic", tree="a")
    github.add(
        "pull_request", "2026-12-15T12:00:00", passed_when_run_again, branch="flaky", tree="b"
    )
    github.add("pull_request", "2026-12-16T12:00:00", [_job("lint", "cancelled")], branch="stopped")
    github.add("pull_request", "2026-12-16T13:00:00", [], branch="topic", status="in_progress")
    github.add("pull_request", "2026-12-20T23:59:00", late, branch="topic")
    github.add("pull_request", "2026-12-21T00:00:00", failed, branch="day after")
    github.add("push", "2026-12-14T09:00:00", failed, tree="b", conclusion="failure")
    github.add("push", "2026-12-15T09:00:00", passed, tree="a")
    github.add("push", "2026-12-16T09:00:00", failed, tree="never in a pull request")
    github.add("push", "2026-12-16T10:00:00", failed, tree="never passed")
    github.add("push", "2026-12-17T09:00:00", [_job("lint", "cancelled")], tree="a")
    github.add("push", "2026-12-18T09:00:00", failed, tree="a", branch="topic")

    assert show("--since", "2026-12-14", "--until", "2026-12-20") == {
        "PR 첫 CI 통과율": "67% (3번 중 2번)",
        "통과한 PR의 CI 시간": "25.0분 (2번의 중앙값)",
        "첫 실패가 보일 때까지": "4.0분 (1번의 중앙값)",
        "같은 코드를 main에서 다시 돌렸을 때 실패율": "50% (2번 중 1번), 2026-12-14부터",
        "PR의 잡이 러너를 기다린 시간": "중앙값 6초, 느린 5%는 60초 이상, 최대 60초 (잡 8개)",
        "통과율에 넣지 않은 PR 실행": "취소 1번, 아직 도는 실행 1번",
        "flaky": "0% (1번 중 0번)",
        "topic": "100% (2번 중 2번)",
    }


def test_default_is_seven_days_and_four_weeks_for_main(github: GitHub, show: Any) -> None:
    green, red = [_job("lint")], [_job("lint", "failure")]
    github.add("pull_request", "2026-11-20T12:00:00", green, tree="a")
    github.add("pull_request", "2026-12-14T23:59:00", red)
    github.add("pull_request", "2026-12-15T00:00:00", green)
    github.add("push", "2026-11-23T23:59:00", red, tree="a")
    github.add("push", "2026-11-24T00:00:00", green, tree="a")

    shown = show("--until", "2026-12-21")

    assert shown["PR 첫 CI 통과율"] == "100% (1번 중 1번)"
    main = shown["같은 코드를 main에서 다시 돌렸을 때 실패율"]
    assert main == "0% (1번 중 0번), 2026-11-24부터"


def test_a_period_with_more_runs_than_github_lists_is_read_in_parts(
    github: GitHub, show: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci, "MOST_LISTED_RUNS", 4)
    github.most_listed = 4
    for hour in range(10, 20):
        github.add("pull_request", f"2026-12-14T{hour}:00:00", [_job("lint")])

    shown = show("--since", "2026-12-14", "--until", "2026-12-14")

    assert shown["PR 첫 CI 통과율"] == "100% (10번 중 10번)"


def test_a_list_that_lost_a_run_stops_the_report(github: GitHub, show: Any) -> None:
    github.most_listed = 1
    for hour in (10, 11):
        github.add("pull_request", f"2026-12-14T{hour}:00:00", [_job("lint")])

    with pytest.raises(SystemExit, match="다시 실행"):
        show("--since", "2026-12-14", "--until", "2026-12-14")


def test_a_run_that_no_runner_took_is_a_failed_run(github: GitHub, show: Any) -> None:
    jobs = [_job("lint", "failure", start=1, end=3, runner=None)]
    github.add("pull_request", "2026-12-14T12:00:00", jobs)

    shown = show("--since", "2026-12-14", "--until", "2026-12-14")

    assert shown["PR 첫 CI 통과율"] == "0% (1번 중 0번)"
    assert shown["첫 실패가 보일 때까지"] == "2.0분 (1번의 중앙값)"


def test_a_period_without_runs_has_no_rates(github: GitHub, show: Any) -> None:
    shown = show("--since", "2026-12-14", "--until", "2026-12-14")

    assert shown["PR 첫 CI 통과율"] == "센 실행 없음"
    assert shown["첫 실패가 보일 때까지"] == "센 실행 없음"
    assert shown["PR의 잡이 러너를 기다린 시간"] == "센 잡 없음"
