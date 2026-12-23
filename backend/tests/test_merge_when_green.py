"""scripts/merge-when-green.sh merges only the commit whose required checks all passed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RULESET = Path(".github/rulesets/required-ci.json")
PULL_REQUEST = {
    "state": "OPEN",
    "isDraft": False,
    "baseRefName": "main",
    "headRefOid": "head",
    "url": "https://github.test/pull/7",
}
ACTIONS = 15368
GH = """#!/usr/bin/env bash
echo "$*" >> calls
case "$*" in
  "pr view 7 "*) answer=pull.json ;;
  "api repos/{owner}/{repo}/compare/main...head "*) answer=compare.json ;;
  "api repos/{owner}/{repo}/contents/.github/rulesets/required-ci.json?ref=main "*)
    answer=ruleset.json ;;
  "api --paginate repos/{owner}/{repo}/commits/head/check-runs?filter=all&per_page=100 "*)
    answer=checks.json ;;
  "pr merge "*) echo "$*" > merged; exit ;;
  *) echo "unexpected call: $*" >&2; exit 1 ;;
esac
jq -r "${!#}" "$answer"
"""


def _check(
    number: int, name: str, conclusion: str | None = "success", app: int = ACTIONS
) -> dict[str, Any]:
    return {
        "id": number,
        "name": name,
        "app": {"id": app},
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "html_url": f"https://github.test/job/{number}",
    }


GREEN = [_check(158598674701, "unit"), _check(158598674702, "lint (web)")]


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """Keep the ruleset on main only: a list in the script or in a branch may be old or shorter."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(REPO_ROOT / "scripts/merge-when-green.sh", tmp_path / "scripts")
    required = [{"context": check["name"], "integration_id": ACTIONS} for check in GREEN]
    rule = {
        "type": "required_status_checks",
        "parameters": {"required_status_checks": required},
    }
    (tmp_path / "ruleset.json").write_text(json.dumps({"rules": [{"type": "deletion"}, rule]}))
    (tmp_path / "gh").write_text(GH)
    (tmp_path / "gh").chmod(0o755)
    (tmp_path / "pull.json").write_text(json.dumps(PULL_REQUEST))
    (tmp_path / "compare.json").write_text('{"behind_by": 0}')
    _report(tmp_path, GREEN)
    return tmp_path


def _report(checkout: Path, *pages: list[dict[str, Any]]) -> None:
    text = "\n".join(json.dumps({"check_runs": page}) for page in pages)
    (checkout / "checks.json").write_text(text)


def _run(checkout: Path, *arguments: str) -> tuple[int, str, str | None]:
    """Return the exit code, everything printed, and the merge command if there was one."""
    done = subprocess.run(
        [str(checkout / "scripts/merge-when-green.sh"), *arguments],
        env={**os.environ, "PATH": f"{checkout}:{os.environ['PATH']}"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    merged = checkout / "merged"
    return done.returncode, done.stdout, merged.read_text() if merged.exists() else None


def test_merges_exactly_the_commit_it_checked(checkout: Path) -> None:
    _report(checkout, [*GREEN, _check(158598674703, "not required", "failure")])

    code, _, merged = _run(checkout, "7")

    assert (code, merged) == (0, "pr merge 7 --merge --match-head-commit head\n")


@pytest.mark.parametrize(
    ("pages", "line"),
    [
        pytest.param(
            [GREEN[1:]], "unit: 결과 없음 https://github.test/pull/7/checks", id="missing"
        ),
        pytest.param([[]], "lint (web): 결과 없음 https://github.test/pull/7/checks", id="no run"),
        *(
            pytest.param(
                [[*GREEN, _check(158598674709, "unit", conclusion)]],
                f"unit: {conclusion or 'in_progress'} https://github.test/job/158598674709",
                id=f"newest is {conclusion or 'running'}",
            )
            for conclusion in ("failure", "timed_out", "cancelled", "skipped", None)
        ),
        pytest.param(
            [[_check(158598674709, "unit", "failure")], GREEN],
            "unit: failure https://github.test/job/158598674709",
            id="old success on a later page",
        ),
        pytest.param(
            [[*GREEN[1:], _check(158598674709, "unit", app=1)]],
            "unit: 결과 없음 https://github.test/pull/7/checks",
            id="success from another app",
        ),
    ],
)
def test_names_the_check_that_is_not_green_and_does_not_merge(
    checkout: Path, pages: list[list[dict[str, Any]]], line: str
) -> None:
    _report(checkout, *pages)

    code, shown, merged = _run(checkout, "7")

    assert (code, merged) == (1, None)
    assert f"  {line}" in shown.splitlines()


def test_a_check_that_passed_when_run_again_does_not_block(checkout: Path) -> None:
    _report(checkout, [*GREEN, _check(158598674600, "unit", "failure")])

    assert _run(checkout, "7")[2] is not None


@pytest.mark.parametrize(
    "change",
    [{"state": "CLOSED"}, {"state": "MERGED"}, {"isDraft": True}, {"baseRefName": "develop"}],
)
def test_refuses_a_pull_request_that_is_not_ready_for_main(
    checkout: Path, change: dict[str, Any]
) -> None:
    (checkout / "pull.json").write_text(json.dumps(PULL_REQUEST | change))

    code, shown, merged = _run(checkout, "7")

    assert (code, merged) == (1, None)
    assert "병합하지 않았습니다" in shown


def test_says_that_the_branch_is_behind_and_goes_on(checkout: Path) -> None:
    (checkout / "compare.json").write_text('{"behind_by": 3}')

    code, shown, merged = _run(checkout, "7")

    assert (code, merged is None) == (0, False)
    assert "main의 최근 커밋 3개가 없습니다" in shown


@pytest.mark.parametrize("arguments", [(), ("7", "--admin"), ("--admin",), ("topic",)])
def test_takes_one_number_and_no_options(checkout: Path, arguments: tuple[str, ...]) -> None:
    code, shown, merged = _run(checkout, *arguments)

    assert (code, merged) == (1, None)
    assert "사용법" in shown
    assert not (checkout / "calls").exists()


def test_reads_the_ruleset_of_this_repository(checkout: Path) -> None:
    ruleset = (REPO_ROOT / RULESET).read_text(encoding="utf-8")
    (checkout / "ruleset.json").write_text(ruleset)
    _report(checkout, [])

    code, shown, merged = _run(checkout, "7")

    assert (code, merged) == (1, None)
    (rule,) = json.loads(ruleset)["rules"]
    for check in rule["parameters"]["required_status_checks"]:
        assert f"  {check['context']}: 결과 없음 https://github.test/pull/7/checks" in shown


def test_an_empty_ruleset_never_means_ready(checkout: Path) -> None:
    (checkout / "ruleset.json").write_text('{"rules": []}')

    code, _, merged = _run(checkout, "7")

    assert (code, merged) == (1, None)


def test_a_listing_that_broke_off_never_means_ready(checkout: Path) -> None:
    (checkout / "gh").write_text(GH + '[[ "$answer" != checks.json ]]\n')

    code, _, merged = _run(checkout, "7")

    assert (code, merged) == (1, None)
