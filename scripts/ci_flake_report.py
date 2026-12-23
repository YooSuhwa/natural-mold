"""Report how often the first CI run of a pull request passes and how long people wait for it.

docs/exec-plans/active/2026-12-22-test-ci-plan.md defines every number. Only the first attempt of a
run counts, so a run that passed after a rerun is a failed one. Days are days in Korea.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from itertools import chain
from statistics import median
from typing import Any
from urllib.parse import urlencode

KST = timezone(timedelta(hours=9))
FAILED = {"failure", "timed_out"}
SHARDS_OF_COLLECTING_JOB = {
    "backend": "backend-unit",
    "backend-postgres": "postgres-shard",
    "frontend": "frontend-unit",
}
MOST_LISTED_RUNS = 1000


def read_pages(path: str) -> list[dict[str, Any]]:
    command = ["gh", "api", "--paginate", "--slurp", f"repos/{{owner}}/{{repo}}/actions/{path}"]
    return json.loads(subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout)


def list_runs(event: str, since: datetime, until: datetime) -> dict[int, dict[str, Any]]:
    """Return the CI runs by id, halving a period that holds more runs than GitHub lists."""
    created = f"{since.isoformat(timespec='seconds')}..{until.isoformat(timespec='seconds')}"
    query = urlencode({"event": event, "created": created, "per_page": 100})
    pages = read_pages(f"workflows/ci.yml/runs?{query}")
    if pages[0]["total_count"] > MOST_LISTED_RUNS:
        middle = since + (until - since) / 2
        return list_runs(event, since, middle) | list_runs(event, middle, until)
    runs = {run["id"]: run for page in pages for run in page["workflow_runs"]}
    if len(runs) != pages[0]["total_count"]:
        raise SystemExit("읽는 동안 실행 목록이 바뀌었습니다. 다시 실행하세요.")
    return runs


def first_attempt(run_id: int) -> tuple[int, list[dict[str, Any]]]:
    pages = read_pages(f"runs/{run_id}/jobs?filter=all&per_page=100")
    return run_id, [job for page in pages for job in page["jobs"] if job["run_attempt"] == 1]


def first_attempts(runs: Iterable[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """Return the jobs of the first attempt of every finished run."""
    with ThreadPoolExecutor(8) as pool:
        finished = [run["id"] for run in runs if run["status"] == "completed"]
        return dict(pool.map(first_attempt, finished))


def failed_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the failed jobs without those that only collect the results of shards in this run."""
    collecting = {
        name
        for name, shards in SHARDS_OF_COLLECTING_JOB.items()
        if any(job["name"].startswith(shards) for job in jobs)
    }
    return [job for job in jobs if job["conclusion"] in FAILED and job["name"] not in collecting]


def result(jobs: list[dict[str, Any]]) -> str:
    """Return 통과 or 실패, or the reason why the run tells nothing about its code."""
    conclusions = {job["conclusion"] for job in jobs}
    if failed_jobs(jobs) or (conclusions & FAILED and "cancelled" not in conclusions):
        return "실패"
    if not jobs:
        return "잡 없음"
    return "취소" if conclusions & {"cancelled", None} else "통과"


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def seconds(start: str, end: str) -> float:
    return (moment(end) - moment(start)).total_seconds()


def seconds_until_green(run: dict[str, Any], jobs: list[dict[str, Any]]) -> float:
    return seconds(run["created_at"], max(job["completed_at"] for job in jobs))


def started(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [job for job in jobs if job["runner_id"]]


def seconds_until_first_failure(jobs: list[dict[str, Any]]) -> float:
    return seconds(
        min(job["started_at"] for job in started(jobs) or jobs),
        min(job["completed_at"] for job in failed_jobs(jobs)),
    )


def share(outcome: str, counts: Counter[str]) -> str:
    counted, part = counts["통과"] + counts["실패"], counts[outcome]
    return f"{part / counted:.0%} ({counted}번 중 {part}번)" if counted else "센 실행 없음"


def typical_minutes(times: list[float]) -> str:
    return f"{median(times) / 60:.1f}분 ({len(times)}번의 중앙값)" if times else "센 실행 없음"


def waiting(jobs: list[dict[str, Any]]) -> str:
    """Leave out the jobs that never got a runner: GitHub gives them a start time all the same."""
    waits = sorted(seconds(job["created_at"], job["started_at"]) for job in started(jobs))
    if not waits:
        return "센 잡 없음"
    return (
        f"중앙값 {median(waits):.0f}초, 느린 5%는 {waits[int(len(waits) * 0.95)]:.0f}초 이상, "
        f"최대 {waits[-1]:.0f}초 (잡 {len(waits)}개)"
    )


def report(since: datetime, main_since: datetime, until: datetime) -> str:
    """Compare main also with pull request runs from the four weeks before the period."""
    pulls = list_runs("pull_request", main_since - timedelta(days=28), until)
    pushes = list_runs("push", main_since, until)
    passed = {
        run["head_commit"]["tree_id"] for run in pulls.values() if run["conclusion"] == "success"
    }
    recent = [run for run in pulls.values() if moment(run["created_at"]) >= since]
    pull_jobs = first_attempts(recent)
    main_jobs = first_attempts(
        run
        for run in pushes.values()
        if run["head_branch"] == "main" and run["head_commit"]["tree_id"] in passed
    )

    results = {run_id: result(jobs) for run_id, jobs in pull_jobs.items()}
    counts = Counter(results.values())
    main_counts = Counter(map(result, main_jobs.values()))
    not_counted = {why: count for why, count in counts.items() if why not in {"통과", "실패"}}
    if running := len(recent) - len(results):
        not_counted["아직 도는 실행"] = running
    branches: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for run_id, outcome in results.items():
        if outcome not in not_counted:
            branches[pulls[run_id]["head_branch"]][outcome] += 1
    green = [
        seconds_until_green(pulls[run_id], jobs)
        for run_id, jobs in pull_jobs.items()
        if results[run_id] == "통과"
    ]
    red = [seconds_until_first_failure(jobs) for jobs in pull_jobs.values() if failed_jobs(jobs)]
    lines = [
        f"CI 보고서 {since:%Y-%m-%d}부터 {until:%Y-%m-%d}까지 (한국 시간, 실행마다 첫 시도만)",
        "",
        f"PR 첫 CI 통과율: {share('통과', counts)}",
        f"통과한 PR의 CI 시간: {typical_minutes(green)}",
        f"첫 실패가 보일 때까지: {typical_minutes(red)}",
        f"같은 코드를 main에서 다시 돌렸을 때 실패율: {share('실패', main_counts)}, "
        f"{main_since:%Y-%m-%d}부터",
        f"PR의 잡이 러너를 기다린 시간: {waiting(list(chain(*pull_jobs.values())))}",
    ]
    if not_counted:
        reasons = ", ".join(f"{why} {count}번" for why, count in not_counted.items())
        lines.append(f"통과율에 넣지 않은 PR 실행: {reasons}")
    lines += ["", "브랜치별 PR 첫 CI 통과율"]
    lines += [
        f"  {branch}: {share('통과', found)}"
        for branch, found in sorted(branches.items(), key=lambda row: (-row[1]["실패"], row[0]))
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="PR과 main의 CI 통과율과 걸린 시간을 봅니다.")
    parser.add_argument(
        "--since",
        type=date.fromisoformat,
        help="첫날(예: 2026-12-01). 없으면 최근 7일, main은 최근 28일을 봅니다.",
    )
    parser.add_argument(
        "--until",
        type=date.fromisoformat,
        default=datetime.now(KST).date(),
        help="마지막 날. 없으면 오늘까지 봅니다.",
    )
    options = parser.parse_args()
    if options.since and options.since > options.until:
        parser.error("--since는 --until보다 늦을 수 없습니다.")
    since = options.since or options.until - timedelta(days=7 - 1)
    main_since = options.since or options.until - timedelta(days=28 - 1)
    print(
        report(
            datetime.combine(since, time.min, KST),
            datetime.combine(main_since, time.min, KST),
            datetime.combine(options.until, time.max, KST),
        )
    )


if __name__ == "__main__":
    main()
