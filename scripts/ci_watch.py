"""Keep one issue open for as long as a workflow has failed on main and not passed since.

The state comes from GitHub every time, so running this again changes nothing. The repository is
public: the issue holds job names and addresses only, never a line of a log.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from ci_flake_report import FAILED, KST, failed_jobs, moment

AUTHOR = "github-actions[bot]"
BROKEN = FAILED | {"startup_failure"}
TIME_LIMIT = "exceeded the maximum execution time"
EVERY_JOB = {"push", "schedule"}


def gh(method: str, path: str, payload: dict[str, str] | None = None) -> Any:
    command = ["gh", "api", "--method", method, f"repos/{{owner}}/{{repo}}/{path}"]
    if payload:
        command += ["--input", "-"]
    answer = subprocess.run(
        command, input=json.dumps(payload), stdout=subprocess.PIPE, text=True, check=True
    )
    return json.loads(answer.stdout)


def runs_on_main(run_id: str) -> list[dict[str, Any]]:
    """Return the runs of the same workflow that passed, failed or were stopped, newest first.

    GitHub lists a run some seconds after it ended, so the run that just ended is read by itself. A
    fork can call its branch main too; its pull requests say nothing about main.
    """
    ended = gh("GET", f"actions/runs/{run_id}")
    query = "branch=main&status=completed&per_page=100"
    listed = gh("GET", f"actions/workflows/{ended['workflow_id']}/runs?{query}")["workflow_runs"]
    runs = {
        run["id"]: run
        for run in [*listed, ended]
        if run["event"] != "pull_request"
        and run["head_branch"] == "main"
        and run["head_repository"]["full_name"] == run["repository"]["full_name"]
        and run["conclusion"] in BROKEN | {"success", "cancelled"}
    }
    return sorted(runs.values(), key=lambda run: run["run_number"], reverse=True)


def open_issues(marker: str) -> list[dict[str, Any]]:
    return [
        issue
        for issue in gh("GET", "issues?state=open&creator=github-actions%5Bbot%5D&per_page=100")
        if issue["user"]["login"] == AUTHOR and marker in (issue["body"] or "")
    ]


def jobs_of(run: dict[str, Any]) -> list[dict[str, Any]]:
    return gh("GET", f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]


def ran_out_of_time(job: dict[str, Any]) -> bool:
    """Tell a job that GitHub stopped at its time limit from one that somebody cancelled.

    GitHub calls both, and their runs, cancelled. So does it when the next push takes their place.
    Only an annotation of the job gives the reason.
    """
    return job["conclusion"] == "cancelled" and any(
        TIME_LIMIT in annotation["message"]
        for annotation in gh("GET", f"check-runs/{job['id']}/annotations?per_page=100")
    )


def unsettled(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the failed runs, newest first, whose jobs have not passed since.

    A merge and a night start different E2E jobs, so one says nothing about the other. A run that
    somebody started by hand has the jobs of both. A cancelled run failed if a job ran out of time.
    """
    passed: set[str] = set()
    failed = []
    for run in runs:
        jobs = EVERY_JOB if run["event"] == "workflow_dispatch" else {run["event"]}
        if run["conclusion"] == "success":
            passed |= jobs
        elif not jobs <= passed and (
            run["conclusion"] in BROKEN or any(map(ran_out_of_time, jobs_of(run)))
        ):
            failed.append(run)
    return failed


def link(run: dict[str, Any]) -> str:
    return f"[{moment(run['created_at']).astimezone(KST):%Y-%m-%d %H:%M}]({run['html_url']})"


def describe(run: dict[str, Any]) -> str:
    jobs = jobs_of(run)
    late = [job for job in jobs if ran_out_of_time(job)]
    failed = failed_jobs(jobs) + late or [job for job in jobs if job["conclusion"] in FAILED]
    names = ", ".join(
        f"[{job['name']}]({job['html_url']}){' (제한 시간 초과)' if job in late else ''}"
        for job in failed
    )
    return f"- {link(run)} {names or '시작하지 못했습니다'}"


def main(run_id: str) -> None:
    runs = runs_on_main(run_id)
    passed = [run for run in runs if run["conclusion"] == "success"]
    failed = unsettled(runs)
    if not passed and not failed:
        return
    marker = f"<!-- ci-watch {runs[0]['workflow_id']} -->"
    issues = open_issues(marker)
    if not failed:
        for issue in issues:
            path = f"issues/{issue['number']}"
            gh("PATCH", path, {"state": "closed"})
            gh("POST", f"{path}/comments", {"body": f"{link(passed[0])} 실행이 통과해 닫습니다."})
        return

    text = {
        "title": f"main 실패: {runs[0]['name']}",
        "body": "\n".join(
            [
                marker,
                "마지막으로 통과한 뒤 main에서 실패한 실행과 잡입니다. 시각은 한국 시간입니다.",
                "",
                *map(describe, failed),
                "",
                f"실패한 이유는 `gh run view {failed[0]['id']} --log-failed`로 봅니다. "
                "번호는 실행 주소의 마지막 숫자입니다. 다시 통과하면 이 이슈는 저절로 닫힙니다.",
            ]
        ),
    }
    if not issues:
        gh("POST", "issues", text)
    elif any(issues[0][field] != value for field, value in text.items()):
        gh("PATCH", f"issues/{issues[0]['number']}", text)


if __name__ == "__main__":
    main(sys.argv[1])
