"""A new or edited test runs several times before it is merged (scripts/repeat_new_tests.py)."""

from __future__ import annotations

import difflib
import os
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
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


@pytest.mark.skip
@pytest.mark.parametrize("number", [1, 2])
def test_table(number):
    assert number
    assert number < 3


async def test_fixture(room):
    assert room


def test_helper():
    assert helper(1)


class TestGroup:
    def test_inside(self):
        assert LIMIT == 3
"""
SHARED: str = """\


pytestmark = pytest.mark.slow


@pytest.fixture(autouse=True)
def cleaned(room):
    yield
"""
VITEST: str = """\
import {
  expect,
  it,
} from 'vitest'

vi.mock('./door')

// About rooms.
describe('rooms', () => {
  it('opens', () => {
    expect(open()).toBe(true)
  })

  beforeEach(close)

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
    assert repeat.changed_lines(DIFF) == {"backend/tests/test_a.py": [(3, 3), (9, 10), (18, 20)]}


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


@pytest.mark.parametrize("line", ["pytestmark = pytest.mark.slow", "    yield", "    return LIMIT"])
def test_what_every_python_test_uses_repeats_them_all(line: str) -> None:
    source = PYTHON + SHARED
    number = source.splitlines().index(line) + 1
    every = ["test_table", "test_fixture", "test_helper", "TestGroup"]
    assert repeat.changed_python_tests(source, [(number, number)]) == every


@pytest.mark.parametrize("line", ["@pytest.mark.skip\n", "    assert number < 3\n"])
def test_a_removed_line_changes_the_test_around_it(line: str) -> None:
    source = PYTHON.replace(line, "")
    diff = difflib.unified_diff(PYTHON.splitlines(), source.splitlines(), "a/x", "b/x", n=0)
    changes = repeat.changed_lines("\n".join(diff))["x"]
    assert repeat.changed_python_tests(source, changes) == ["test_table"]


@pytest.mark.parametrize(
    ("line", "tests"),
    [
        ("  expect,", []),
        ("} from 'vitest'", []),
        ("// About rooms.", []),
        ("  })", ["opens"]),
        ("    expect(open()).toBe(true)", ["opens"]),
        ("    ['two', 2],", ["counts %s"]),
        ("    expect(count(name)).toBe(number)", ["counts %s"]),
        ("vi.mock('./door')", ["opens", "counts %s"]),
        ("describe('rooms', () => {", ["opens", "counts %s"]),
        ("  beforeEach(close)", ["opens", "counts %s"]),
    ],
)
def test_a_vitest_test_includes_its_table(line: str, tests: list[str]) -> None:
    lines = VITEST.splitlines()
    number = lines.index(line) + 1
    calls = {
        next(n for n, text in enumerate(lines, 1) if f"('{name}'" in text): name
        for name in ("opens", "counts %s")
    }
    found = repeat.changed_vitest_tests(VITEST, [*calls], [(number, number)])
    assert [calls[call] for call in found] == tests


def test_a_quarantined_test_is_not_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "backend/tests"
    folder.mkdir(parents=True)
    (folder / "test_a.py").write_text("def test_one(): ...\ndef test_two(): ...\n")
    (folder / "quarantine.toml").write_text('[[tests]]\ntest = "tests/test_a.py::test_one[x]"\n')
    diff = "+++ b/backend/tests/test_a.py\n@@ -0,0 +1,2 @@"
    monkeypatch.setattr(repeat, "ROOT", tmp_path)
    monkeypatch.setattr(repeat, "git", lambda *arguments: diff)
    monkeypatch.setattr(repeat, "needing_postgres", lambda tests: set())

    assert repeat.changed_tests("base") == (["tests/test_a.py::test_two"], [], [])


def test_a_class_can_need_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = (
        "tests/test_a.py::TestRooms::test_one[x]\ntests/test_a.py::test_two\n\n2 tests collected"
    )
    collected = subprocess.CompletedProcess((), 0, stdout=listed)
    monkeypatch.setattr(repeat.subprocess, "run", lambda *args, **options: collected)

    names = [f"tests/test_a.py::{name}" for name in ("TestRooms", "test_two", "test_three")]
    assert repeat.needing_postgres(names) == {*names[:2]}


@pytest.mark.parametrize(("sensitive", "at_once"), [(set(), True), ({"tests/test_a.py"}, False)])
def test_only_time_sensitive_postgres_tests_run_alone(
    sensitive: set[str], at_once: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = threading.Barrier(repeat.POSTGRES_ROUNDS)

    def run(*args: object) -> tuple[int, str]:
        try:
            others.wait(30 if at_once else 0.2)
        except threading.BrokenBarrierError:
            return 1, "ran alone"
        return 0, ""

    monkeypatch.setattr(repeat, "run", run)
    monkeypatch.setattr(repeat, "time_sensitive_files", lambda: sensitive)

    assert repeat.repeat_postgres_tests(["tests/test_a.py::test_one"], 0)[0] is at_once


def test_a_failure_is_known_before_the_time_is_up(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[Sequence[str]] = []

    def run(command: Sequence[str], *rest: object) -> tuple[int, str]:
        commands.append(command)
        return 0, ""

    monkeypatch.setattr(repeat, "run", run)
    repeat.repeat_vitest(["src/a.test.ts:3"], 0)
    repeat.repeat_postgres_tests(["tests/test_a.py::test_one"], 0)

    assert len(commands) == repeat.ROUNDS + repeat.POSTGRES_ROUNDS
    assert all("--bail=1" in command or "-x" in command for command in commands)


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
