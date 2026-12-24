"""Repeat the tests that a change adds or edits, to notice one that fails now and then.

Usage: backend/.venv/bin/python scripts/repeat_new_tests.py [BASE]

Unit tests and Vitest run ten times, in three minutes. PostgreSQL tests run three times, all at
once, because every run starts a database of its own, and get three minutes more. When the time is
up, the tests that did not get all their runs are named; that alone is no failure.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUNDS = 10
POSTGRES_ROUNDS = 3
SECONDS = 180
NO_TESTS_COLLECTED = 5
PYTEST = ("uv", "run", "pytest", "-q")
VITEST = "node_modules/.bin/vitest"
POSTGRES = ("bash", "scripts/run-isolated-postgres-tests.sh", "paths")
TEST_FILES = (":(glob)backend/tests/**/test_*.py", ":(glob)frontend/**/*.test.*")
HUNK = re.compile(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@")

type Lines = list[tuple[int, int]]
type Runs = list[tuple[int | None, str]]


def git(*arguments: str) -> str:
    command = ["git", "-c", "core.quotePath=off", *arguments]
    result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True)
    return result.stdout


def changed_lines(diff: str) -> dict[str, Lines]:
    """Return the first and last line of every change; where lines went, the last comes first."""
    files: dict[str, Lines] = {}
    path = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line.removeprefix("+++ ").removeprefix("b/")
        elif (hunk := HUNK.match(line)) and path != "/dev/null":
            first, count = int(hunk[1]), int(hunk[2] or 1)
            lines = (first, first + count - 1) if count else (first + 1, first)
            files.setdefault(path, []).append(lines)
    return files


def touch(changes: Lines, first: int, last: int) -> bool:
    return any(start <= last and first <= end for start, end in changes)


def _mentions(node: ast.AST) -> Iterator[str]:
    for part in ast.walk(node):
        match part:
            case ast.Name(id=name) | ast.arg(arg=name) | ast.Constant(value=str(name)):
                yield name


def changed_python_tests(source: str, changes: Lines) -> list[str]:
    """Name the tests that changed, or that use something in the file that changed.

    A class of tests counts as one test.
    """
    tests, changed = [], set()
    uses: dict[str, set[str]] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            continue
        decorators = getattr(node, "decorator_list", [])
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names = {node.name}
            is_fixture = any("pytest.fixture" in ast.unparse(item) for item in decorators)
            if node.name.lower().startswith("test") and not is_fixture:
                tests.append(node.name)
        else:
            names = {
                part.id
                for part in ast.walk(node)
                if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)
            }
        for name in names:
            uses.setdefault(name, set()).update(_mentions(node))
        first = min(item.lineno for item in (node, *decorators))
        if touch(changes, first, node.end_lineno or first):
            changed |= names
    while more := {name for name, used in uses.items() if used & changed} - changed:
        changed |= more
    return [test for test in tests if test in changed]


def first_line(lines: list[str], call: int) -> int:
    """Vitest reports the line of the name; the table of ``it.each`` comes before it."""

    def depth(number: int) -> int:
        return len(lines[number - 1]) - len(lines[number - 1].lstrip())

    first = call
    while first > 1 and lines[first - 1].lstrip().startswith((")", "]", "}", "`")):
        above = range(first - 1, 0, -1)
        first = next((n for n in above if lines[n - 1].strip() and depth(n) <= depth(first)), 1)
    return first


def changed_vitest_tests(source: str, calls: list[int], changes: Lines) -> list[int]:
    """Return the lines of the tests that changed. A test lasts until the next one starts."""
    lines = source.splitlines()
    starts = sorted((first_line(lines, call), call) for call in set(calls))
    ends = [*(first - 1 for first, _ in starts[1:]), len(lines)]
    return [
        call for (first, call), end in zip(starts, ends, strict=True) if touch(changes, first, end)
    ]


def vitest_calls(files: list[str]) -> dict[str, list[int]]:
    """Let Vitest load the files and say on which lines their tests are."""
    with tempfile.TemporaryDirectory() as folder:
        listed = Path(folder) / "tests.json"
        command = [VITEST, "list", "--includeTaskLocation", f"--json={listed}", *files]
        subprocess.run(command, cwd=ROOT / "frontend", check=True)
        calls: dict[str, list[int]] = {file: [] for file in files}
        for test in json.loads(listed.read_text(encoding="utf-8")):
            path = Path(test["file"]).relative_to(ROOT / "frontend").as_posix()
            calls[path].append(test["location"]["line"])
    return calls


def needing_postgres(tests: list[str]) -> set[str]:
    command = [*PYTEST, "--collect-only", "-m", "integration", *tests]
    collected = subprocess.run(command, cwd=ROOT / "backend", stdout=subprocess.PIPE, text=True)
    return {line.partition("[")[0] for line in collected.stdout.splitlines()} & {*tests}


def run(command: Sequence[str], folder: Path, until: float) -> tuple[int | None, str]:
    """Return the exit code, or None when the time was up, and what the command printed."""
    seconds = until - time.time()
    if seconds <= 0:
        return None, ""
    with subprocess.Popen(
        command, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    ) as process:
        try:
            output, _ = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            process.terminate()
            return None, process.communicate()[0]
    return process.returncode, output


def changed_tests(base: str) -> tuple[list[str], list[str], list[str]]:
    """Return the unit tests, the Vitest tests and the PostgreSQL tests that changed."""
    diff = git("diff", "--unified=0", "--find-renames", base, "--", *TEST_FILES)
    changes = changed_lines(diff)
    sources = {path: (ROOT / path).read_text(encoding="utf-8") for path in changes}
    python = [
        f"{path.removeprefix('backend/')}::{test}"
        for path in changes
        if path.startswith("backend/")
        for test in changed_python_tests(sources[path], changes[path])
    ]
    postgres = needing_postgres(python) if python else set()
    files = [path.removeprefix("frontend/") for path in changes if path.startswith("frontend/")]
    vitest = [
        f"{file}:{line}"
        for file, calls in (vitest_calls(files) if files else {}).items()
        for line in changed_vitest_tests(
            sources[f"frontend/{file}"], calls, changes[f"frontend/{file}"]
        )
    ]
    return [test for test in python if test not in postgres], vitest, sorted(postgres)


def repeat_unit_tests(tests: list[str], until: float) -> tuple[bool, str]:
    plugin = ("-p", "tests.repeat_plugin", f"--rounds={ROUNDS}", f"--until={until}")
    result = subprocess.run(
        [*PYTEST, "-n", "4", *plugin, *tests],
        cwd=ROOT / "backend",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return result.returncode in {0, NO_TESTS_COLLECTED}, result.stdout


def repeat_vitest(tests: list[str], until: float) -> tuple[bool, str]:
    runs = [run([VITEST, "run", *tests], ROOT / "frontend", until) for _ in range(ROUNDS)]
    return summarize("Vitest", tests, runs)


def repeat_postgres_tests(tests: list[str], until: float) -> tuple[bool, str]:
    with ThreadPoolExecutor() as pool:
        runs = [pool.submit(run, [*POSTGRES, *tests], ROOT, until) for _ in range(POSTGRES_ROUNDS)]
    return summarize("PostgreSQL 테스트", tests, [done.result() for done in runs])


def summarize(name: str, tests: list[str], runs: Runs) -> tuple[bool, str]:
    failures = [output for code, output in runs if code]
    unfinished = sum(code is None for code, _ in runs)
    report = [
        *failures[:1],
        f"{name}: {len(runs)}번 가운데 {len(failures)}번 실패했습니다.",
    ]
    if unfinished:
        report += [f"시간이 다 돼 {unfinished}번은 끝까지 돌리지 못했습니다.", *tests]
    return not failures, "\n  ".join(report)


def main(base: str) -> int:
    unit, vitest, postgres = changed_tests(base)
    print("반복할 테스트:", *(unit + vitest + postgres or ["없음"]), sep="\n  ", flush=True)
    until = time.time() + SECONDS
    with ThreadPoolExecutor() as pool:
        repeats = [
            pool.submit(repeat, tests, until)
            for repeat, tests in ((repeat_unit_tests, unit), (repeat_vitest, vitest))
            if tests
        ]
    results = [repeat.result() for repeat in repeats]
    if postgres:
        results.append(repeat_postgres_tests(postgres, time.time() + SECONDS))
    print(*(report for _, report in results), sep="\n\n")
    if all(passed for passed, _ in results):
        return 0
    print(
        "\n반복한 테스트가 실패했습니다. 한 번이라도 실패하는 테스트는 나중에 이유 없이 CI를 "
        "막습니다. 시간이나 순서에 기대는 곳을 고쳐 주세요.\n"
        f"다시 돌리기: backend/.venv/bin/python scripts/repeat_new_tests.py {base}"
    )
    return 1


if __name__ == "__main__":
    given = sys.argv[1:] or git("merge-base", "origin/main", "HEAD").split()
    raise SystemExit(main(given[0]))
