"""A new or edited test runs several times before it is merged (scripts/repeat_new_tests.py)."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND.parent / "scripts"))

import repeat_new_tests as repeat  # noqa: E402

DIFF = """\
diff --git a/backend/tests/test_a.py b/backend/tests/test_a.py
--- a/backend/tests/test_a.py
+++ b/backend/tests/test_a.py
@@ -3 +3 @@ def test_one():
-    assert 1
+    assert 2
@@ -10,2 +9,0 @@ def test_two():
-    first()
-    second()
@@ -20,0 +18,3 @@ def test_three():
+    first()
+    second()
+    third()
diff --git a/frontend/src/gone.test.ts b/frontend/src/gone.test.ts
--- a/frontend/src/gone.test.ts
+++ /dev/null
@@ -1,3 +0,0 @@
-it('is gone', () => {
-  expect(1).toBe(1)
-})
"""
PYTHON: str = """\
import asyncio

LIMIT = 3


@pytest.fixture
def room():
    return LIMIT


def helper(value):
    return value


@pytest.mark.parametrize("number", [1, 2])
def test_table(number):
    assert number


async def test_fixture(room):
    assert room


def test_helper():
    assert helper(1)


class TestGroup:
    def test_inside(self):
        assert LIMIT == 3
"""
VITEST: str = """\
import { expect, it } from 'vitest'

describe('rooms', () => {
  it('opens', () => {
    expect(open()).toBe(true)
  })

  it.each([
    ['one', 1],
    ['two', 2],
  ])('counts %s', (name, number) => {
    expect(count(name)).toBe(number)
  })
})
"""
TRIAL = """
import os
from pathlib import Path
from tests import time_limits

RUNS = Path(__file__).with_name("runs.txt")


def _note(name):
    assert "GITHUB_STEP_SUMMARY" not in os.environ
    with RUNS.open("a") as runs:
        runs.write(f"{name} {time_limits.new_id()}\\n")


def test_first():
    _note("first")


def test_second():
    _note("second")
"""


def test_a_diff_tells_which_lines_changed() -> None:
    assert repeat.changed_lines(DIFF) == {"backend/tests/test_a.py": [(3, 3), (10, 9), (18, 20)]}


@pytest.mark.parametrize(
    ("line", "tests"),
    [
        ("import asyncio", []),
        ("LIMIT = 3", ["test_fixture", "TestGroup"]),
        ("    return LIMIT", ["test_fixture"]),
        ("    return value", ["test_helper"]),
        ('@pytest.mark.parametrize("number", [1, 2])', ["test_table"]),
        ("    assert number", ["test_table"]),
        ("        assert LIMIT == 3", ["TestGroup"]),
    ],
)
def test_python_tests_follow_what_they_use(line: str, tests: list[str]) -> None:
    number = PYTHON.splitlines().index(line) + 1
    assert repeat.changed_python_tests(PYTHON, [(number, number)]) == tests


@pytest.mark.parametrize(
    ("line_above", "tests"), [("async def test_fixture(room):", ["test_fixture"]), ("", [])]
)
def test_a_removed_line_changes_the_test_around_it(line_above: str, tests: list[str]) -> None:
    number = PYTHON.splitlines().index(line_above) + 1
    assert repeat.changed_python_tests(PYTHON, [(number + 1, number)]) == tests


@pytest.mark.parametrize(
    ("line", "tests"),
    [
        ("import { expect, it } from 'vitest'", []),
        ("    expect(open()).toBe(true)", ["  it('opens', () => {"]),
        ("    ['two', 2],", ["  ])('counts %s', (name, number) => {"]),
        ("    expect(count(name)).toBe(number)", ["  ])('counts %s', (name, number) => {"]),
    ],
)
def test_a_vitest_test_includes_its_table(line: str, tests: list[str]) -> None:
    lines = VITEST.splitlines()
    number = lines.index(line) + 1
    calls = [index for index, text in enumerate(lines, 1) if "('" in text and "=> {" in text][1:]
    found = repeat.changed_vitest_tests(VITEST, calls, [(number, number)])
    assert [lines[call - 1] for call in found] == tests


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[int | None]:
    codes = iter(request.param)
    monkeypatch.setattr(repeat, "changed_tests", lambda base: ([], ["src/a.test.ts:3"], []))
    monkeypatch.setattr(repeat, "run", lambda *args: (next(codes), "what it printed"))
    return codes


@pytest.mark.parametrize(
    ("runs", "exit_code", "printed"),
    [
        ([0] * 10, 0, "Vitest: 10번 가운데 0번 실패했습니다."),
        ([0] * 9 + [1], 1, "what it printed\n  Vitest: 10번 가운데 1번 실패했습니다."),
        ([0] * 4 + [None] * 6, 0, "6번은 끝까지 돌리지 못했습니다.\n  src/a.test.ts:3"),
    ],
    indirect=["runs"],
)
def test_one_failure_is_enough(
    runs: object, exit_code: int, printed: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert repeat.main("base") == exit_code
    assert printed in capsys.readouterr().out


def _repeat_trial(folder: Path, *options: str) -> subprocess.CompletedProcess[str]:
    (folder / "test_trial.py").write_text(TRIAL)
    plugins = ("-p", "tests.time_limits", "-p", "tests.repeat_plugin")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *plugins, "--rounds=3", *options]
        + ["--rootdir", str(folder), "-c", os.devnull, str(folder)],
        cwd=BACKEND,
        env={**os.environ, "GITHUB_STEP_SUMMARY": os.devnull},
        capture_output=True,
        text=True,
    )


def test_every_round_has_its_own_ids(tmp_path: Path) -> None:
    run = _repeat_trial(tmp_path)

    assert run.returncode == 0, run.stdout
    names, ids = zip(
        *(line.split() for line in (tmp_path / "runs.txt").read_text().splitlines()), strict=True
    )
    assert names == ("first", "second") * 3
    assert len(set(ids)) == 6


def test_the_time_for_repeating_ends(tmp_path: Path) -> None:
    run = _repeat_trial(tmp_path, "--until=0")

    assert run.returncode == 0, run.stdout
    assert "test_trial.py::test_first (3번 남음)" in run.stdout
    assert "test_trial.py::test_second (3번 남음)" in run.stdout
    assert not (tmp_path / "runs.txt").exists()
