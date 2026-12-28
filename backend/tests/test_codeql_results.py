"""A pull request fails on a CodeQL result that nobody has read, and on no other."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.script_modules import SCRIPTS, load_module

gate = load_module("codeql_results")
ROOT = SCRIPTS.parent
SOURCE = "app/files.py"
OPENED = "return open(root / name).read()"
SHIPPED = ("backend/app", "backend/scripts", "frontend/src", "mcp-runtime", "office", "scripts")


def report(line: int, score: str = "7.5", rule: str = "py/path-injection") -> dict[str, Any]:
    found = {
        "ruleId": rule,
        "message": {"text": "This path depends on a\n[user-provided value](1)."},
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": SOURCE},
                    "region": {"startLine": line},
                }
            }
        ],
    }
    known = {"id": "py/path-injection", "properties": {"security-severity": score}}
    tool = {"driver": {"name": "CodeQL"}, "extensions": [{"rules": [known]}]}
    return {"runs": [{"tool": tool, "results": [found]}]}


@pytest.fixture
def check(tmp_path: Path) -> Callable[..., int]:
    (tmp_path / "results").mkdir()
    (tmp_path / "app").mkdir()
    (tmp_path / gate.REVIEWED).parent.mkdir(parents=True)

    def run(source: str, found: dict[str, Any], *reviewed: str) -> int:
        (tmp_path / SOURCE).write_text(source, encoding="utf-8")
        (tmp_path / "results/python.sarif").write_text(json.dumps(found), encoding="utf-8")
        entry = {"rule": "py/path-injection", "path": SOURCE, "code": reviewed, "reason": "시험"}
        (tmp_path / gate.REVIEWED).write_text(json.dumps([entry]), encoding="utf-8")
        return gate.main(str(tmp_path / "results"), tmp_path)

    return run


def test_a_result_fails_until_its_line_is_reviewed(
    check: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    source = f"def read(root, name):\n    {OPENED}\n"
    assert check(source, report(2)) == 1
    told = capsys.readouterr().err
    assert f"{SOURCE}:2 [py/path-injection] This path depends on a [user-provided" in told
    assert str(gate.REVIEWED) in told
    assert check(source, report(2), OPENED) == 0


def test_a_review_follows_the_line_but_not_a_change_of_it(check: Callable[..., int]) -> None:
    moved = f"import os\n\n\ndef read(root, name):\n    {OPENED}\n"
    assert check(moved, report(5), OPENED) == 0
    changed = moved.replace("root / name", "name")
    assert check(changed, report(5), OPENED) == 1


def test_a_review_of_one_rule_does_not_cover_another(check: Callable[..., int]) -> None:
    found = report(1)
    found["runs"][0]["tool"]["driver"]["rules"] = [
        {"id": "py/code-injection", "properties": {"security-severity": "9.3"}}
    ]
    found["runs"][0]["results"][0]["ruleId"] = "py/code-injection"
    assert check(OPENED, found, OPENED) == 1


@pytest.mark.parametrize(("score", "code"), [("3.9", 0), ("4.0", 1)])
def test_only_medium_and_higher_count(check: Callable[..., int], score: str, code: int) -> None:
    assert check(OPENED, report(1, score)) == code


def test_a_scan_that_left_no_result_fails(check: Callable[..., int], tmp_path: Path) -> None:
    assert check(OPENED, {"runs": []}) == 1
    (tmp_path / "results/python.sarif").unlink()
    assert gate.main(str(tmp_path / "results"), tmp_path) == 1


def test_every_reviewed_line_is_still_in_its_file() -> None:
    entries = json.loads((ROOT / gate.REVIEWED).read_text("utf-8"))
    gone = [
        f"{entry['path']}: {code}"
        for entry in entries
        for code in entry["code"]
        if not (ROOT / entry["path"]).is_file()
        or code not in map(str.strip, (ROOT / entry["path"]).read_text("utf-8").split("\n"))
    ]
    assert not gone, (
        "검토한 줄이 바뀌었습니다. 새 코드에도 문제가 없으면 "
        f"{gate.REVIEWED}의 code를 고치고, 없앤 줄이면 항목을 지워 주세요.\n" + "\n".join(gone)
    )
    assert all(entry["reason"].strip() for entry in entries)


def test_the_scan_leaves_out_nothing_that_ships() -> None:
    config = yaml.safe_load((ROOT / ".github/codeql/config.yml").read_text("utf-8"))
    assert set(config) == {"name", "paths-ignore"}
    listed = subprocess.run(
        ["/usr/bin/git", "ls-files", "-z", *SHIPPED],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    shipped = [
        path
        for path in listed.stdout.split("\0")
        if path and "/__tests__/" not in path and "/tests/" not in path and ".test." not in path
    ]
    assert shipped
    left_out = {
        path: pattern
        for pattern in config["paths-ignore"]
        for path in shipped
        if fnmatch(path, pattern) or fnmatch(path, f"{pattern}/*")
    }
    assert not left_out, f"배포하는 코드를 CodeQL 검사에서 뺐습니다: {left_out}"
