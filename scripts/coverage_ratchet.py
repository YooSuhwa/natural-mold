"""Propose higher coverage floors after CI has measured a commit on main.

A push by a workflow starts no CI, so a person opens the pull request. This only keeps a branch and
one issue up to date, and leaves the branch alone while its pull request is open.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from check_coverage_baseline import FRONTEND_MEASUREMENT_COMMANDS, check_update
from ci_watch import AUTHOR, gh, open_issues

type Counts = dict[str, dict[str, int]]

BRANCH = "ci/coverage-ratchet"
MARKER = "<!-- coverage-ratchet -->"
TITLE = "test(coverage): raise the coverage floors"
NAMES = {
    "backend": {"line": "백엔드 줄"},
    "frontend": {
        "statements": "프론트엔드 구문",
        "branches": "프론트엔드 분기",
        "functions": "프론트엔드 함수",
        "lines": "프론트엔드 줄",
    },
}
SMALLEST_RAISE = 0.1


def git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=repo, check=True, stdout=subprocess.PIPE, text=True
    ).stdout.strip()


def raise_floors(repo: Path, kind: str, measured: Counts, commit: str) -> list[str]:
    """Write each value that is above its floor and return them as rows of a table.

    The frontend values move by about 0.02 points between runs of the same code, so nothing changes
    until one value is well above its floor.
    """
    path = repo / kind / "quality/coverage-baseline.json"
    baseline = json.loads(path.read_text(encoding="utf-8"))
    floors = baseline.get("metrics", {"line": baseline})
    percent = {name: count["covered"] * 100 / count["total"] for name, count in measured.items()}
    raises = {name: percent[name] - floor["minimum_percent"] for name, floor in floors.items()}
    if max(raises.values()) < SMALLEST_RAISE:
        return []
    rows = []
    for name in (name for name, points in raises.items() if points > 0):
        before = floors[name]["minimum_percent"]
        rows.append(f"| {NAMES[kind][name]} | {before:.2f}% | {percent[name]:.2f}% |")
        floors[name].update(measured[name], minimum_percent=percent[name])
    baseline["source_commit"] = commit
    if kind == "frontend":
        baseline["measurement_command"] = FRONTEND_MEASUREMENT_COMMANDS[-1]
    path.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
    check_update(path, repo)
    return rows


def keep_one_issue(rows: list[str], commit: str) -> int:
    compare = (
        f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/compare/main...{BRANCH}?expand=1"
    )
    text = {
        "title": "커버리지 하한을 올릴 수 있습니다",
        "body": "\n".join(
            [
                MARKER,
                f"main에서 잰 커버리지가 하한보다 높습니다. [PR을 열어]({compare}) 병합하면 하한이 "
                "오르고 이 이슈는 저절로 닫힙니다.",
                "",
                "| 커버리지 | 지금 하한 | 새 하한 |",
                "| --- | ---: | ---: |",
                *rows,
                "",
                f"{commit}에서 잰 값입니다. PR이 열려 있는 동안에는 값을 바꾸지 않습니다.",
            ]
        ),
    }
    issues = open_issues(MARKER)
    if not issues:
        return int(gh("POST", "issues", text)["number"])
    gh("PATCH", f"issues/{issues[0]['number']}", text)
    return int(issues[0]["number"])


def propose(repo: Path, measured: dict[str, Counts]) -> None:
    commit = git(repo, "rev-parse", "HEAD")
    git(repo, "fetch", "--quiet", "origin", "+refs/heads/main:refs/remotes/origin/main")
    git(repo, "checkout", "--quiet", "-B", BRANCH, "origin/main")
    rows = [
        row for kind, counts in measured.items() for row in raise_floors(repo, kind, counts, commit)
    ]
    if not rows:
        print(f"하한보다 {SMALLEST_RAISE}%p 이상 높은 값이 없어 그대로 둡니다.")
        return
    if gh("GET", f"pulls?state=open&head={{owner}}:{BRANCH}"):
        print(f"{BRANCH} 브랜치의 PR이 열려 있어 그대로 둡니다.")
        return
    issue = keep_one_issue(rows, commit)
    message = f"{TITLE}\n\nMeasured on main at {commit}.\n\nCloses #{issue}"
    author = ("-c", f"user.name={AUTHOR}")
    address = ("-c", f"user.email=41898282+{AUTHOR}@users.noreply.github.com")
    git(repo, *author, *address, "commit", "--quiet", "--all", "--message", message)
    git(repo, "push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{BRANCH}")
    print("\n".join(rows))


if __name__ == "__main__":
    backend, frontend = map(json.loads, sys.argv[1:])
    propose(Path(__file__).resolve().parents[1], {"backend": backend, "frontend": frontend})
