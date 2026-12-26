"""Run the fast checks on this machine before the full suites run in CI.

CHECKS is the only list of them: which changed files need a check, how it runs and how to fix what
it finds. A row without a pattern is too slow for every push. The pre-push hook runs the rows that
match the pushed files and then the related tests, `bun run check` runs every row, and a CI step
whose id is the name of a row gets the fix of that row in the run summary.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

RELATED_GUARDS = {
    "backend/app/marketplace/": "tests/test_marketplace_publication_boundary.py",
}
MOST_RELATED_FILES = 60
UV = "uv run --locked --extra dev"
PYTHON = r"\.pyi?$"
FRONTEND = r"^(frontend|office|packages)/"
ROOM_CODE = (
    r"^(backend/app|frontend/src|office/src|packages/room-client/src|scripts/rooms_contract)/"
)


class Check(NamedTuple):
    name: str
    changed: str | None
    directory: str
    command: str
    fix: str


def frontend_check(name: str, script: str, changed: str | None = None) -> Check:
    return Check(name, changed, "frontend", f"bun run {script}", f"cd frontend && bun run {script}")


ESLINT = frontend_check("eslint", "lint")
CHECKS = (
    Check(
        "skill-grader",
        r"^backend/(vendor/skillevaluator-1\.5\.0/|app/skills/intake/"
        r"(agent_record|agent_evidence|grader_child|grader_process|rule_grader)\.py)",
        "backend",
        f"{UV} python -I -S -B app/skills/intake/grader_child.py verify",
        "backend/vendor/skillevaluator-1.5.0 파일을 고정 배포본에서 다시 가져오세요",
    ),
    Check(
        "ruff",
        r"^backend/.*\.(pyi?|toml)$",
        "backend",
        f"{UV} ruff check .",
        "cd backend && uv run ruff check --fix .",
    ),
    Check(
        "format",
        PYTHON,
        "backend",
        f"{UV} python scripts/check_changed_python_format.py --base BASE",
        "cd backend && uv run ruff format --config pyproject.toml . ../scripts",
    ),
    Check(
        "types",
        PYTHON,
        "backend",
        f"{UV} python scripts/check_changed_python_types.py --base BASE",
        "cd backend && uv run pyright 파일",
    ),
    Check(
        "authz",
        r"^backend/app/|^scripts/.*authz.predicate",
        "backend",
        f"{UV} python ../scripts/check_authz_predicates.py",
        "소유권 비교를 backend/app/authz의 함수로 바꿉니다. 사라진 것은 "
        "scripts/authz-predicate-baseline.json에서 지웁니다",
    ),
    Check(
        "rooms",
        ROOM_CODE,
        "backend",
        f"{UV} python ../scripts/rooms_contract/source_inventory.py",
        "cd backend && uv run python ../scripts/contracts.py update를 실행하고 "
        "REVIEW 자리에 방에서의 동작을 적습니다",
    ),
    Check(
        "tool-gateway",
        r"^backend/(app/.*|tests/test_tool_gateway_boundary)\.py$",
        "backend",
        f"{UV} pytest -q tests/test_tool_gateway_boundary.py",
        "외부 도구 호출을 backend/app/tool_gateway/executors/로 옮깁니다",
    ),
    Check(
        "runtime-dependencies",
        r"^backend/(app|scripts)/",
        "backend",
        f"{UV} python scripts/check_runtime_dependencies.py",
        "금지된 방향의 import를 없앱니다. 사라진 것은 "
        "backend/scripts/runtime-dependency-baseline.json에서 지웁니다",
    ),
    Check(
        "comments",
        "",
        ".",
        "bun run lint:comments --base BASE",
        "새 주석을 지웁니다. 이유는 이름, 테스트, 커밋 메시지, ADR에 남깁니다",
    ),
    Check(
        "docs",
        "",
        "backend",
        f"{UV} python ../scripts/check_docs_consistency.py",
        "끊어진 링크, docs/document-inventory.yaml이나 그 문서의 목차를 고칩니다",
    ),
    frontend_check("i18n", "lint:i18n", FRONTEND),
    frontend_check("design-system", "lint:design-system", FRONTEND),
    frontend_check("frontend-architecture", "lint:frontend-architecture:strict", FRONTEND),
    frontend_check("type-safety", "lint:type-safety", FRONTEND),
    frontend_check("e2e-hygiene", "lint:e2e-hygiene", FRONTEND),
    frontend_check("chat-contract", "lint:chat-contract", FRONTEND),
    frontend_check("prettier", "format:check")._replace(fix="cd frontend && bun run format"),
    ESLINT,
)
GUARDS = Check(
    "guards",
    None,
    "backend",
    f"{UV} pytest -q -n 4 --dist worksteal @tests/guards.txt",
    "실패한 테스트가 알려 준 목록이나 코드를 고칩니다. 모델과 외부 도구는 해당 게이트웨이로 보냅니다. "
    "테스트가 하나도 돌지 않았으면 "
    "cd backend && uv run pytest tests/test_guard_list.py",
)
FULL_SUITES = (
    Check(
        "pytest",
        None,
        "backend",
        f"{UV} pytest -q -n 4 --dist worksteal",
        "cd backend && uv run pytest 파일",
    ),
    Check("pyright", None, "backend", f"{UV} pyright", "cd backend && uv run pyright 파일"),
    frontend_check("tsc", "tsc --noEmit"),
    frontend_check("vitest", "test --run"),
)


def git(*arguments: str) -> str:
    return subprocess.check_output(["git", *arguments], text=True).strip()


def changed_files(old: str, new: str) -> set[str]:
    """Name every file that differs, including deleted files and both names of a moved one."""
    names = subprocess.check_output(["git", "diff", "--name-only", "--no-renames", "-z", old, new])
    return {os.fsdecode(name) for name in names.split(b"\0") if name}


def branch_start(remote: str, tip: str) -> str:
    """Return the newest commit of main that the branch already contains."""
    for name in (remote, "origin"):
        main = f"refs/remotes/{name}/main"
        start = subprocess.run(["git", "merge-base", main, tip], capture_output=True, text=True)
        if start.returncode == 0:
            return start.stdout.strip()
    raise SystemExit("main과 비교할 수 없습니다. git fetch origin main을 먼저 실행하세요.")


def pushed_files(remote: str) -> tuple[str, set[str]]:
    """Read the pushed refs and return the files that differ from main and were not pushed yet."""
    head, base, files = git("rev-parse", "HEAD"), "", set()
    for update in sys.stdin:
        _, tip, destination, old = update.split()
        if not destination.startswith("refs/heads/") or not tip.strip("0"):
            continue
        start = branch_start(remote, tip)
        if subprocess.run(["git", "diff", "--check", start, tip]).returncode:
            raise SystemExit("위 줄의 공백을 고치세요.")
        if tip == head:
            base, branch = start, changed_files(start, tip)
            files |= branch & changed_files(old, tip) if old.strip("0") else branch
    return base, files


def related_tests(files: Iterable[str]) -> list[str]:
    """Return the changed backend tests and the tests of a changed module or model recording."""
    unit, integration = Path("backend/tests"), Path("backend/tests/integration")
    contracts = unit / "llm_contract"
    shared = {
        Path("backend/scripts/record_llm_contract.py"),
        contracts / "recordings.py",
        contracts / "conftest.py",
    }
    skills = {
        Path("backend/scripts/record_skill_evaluation.py"),
        contracts / "skill_cases.py",
        contracts / "skill_replay.py",
    }
    tests, names = set(), set()
    for path in map(Path, files):
        recording = path.is_relative_to(contracts) and path.suffix == ".json"
        skill = path.is_relative_to(contracts / "recorded/skill_evaluation")
        if path in shared or (recording and not skill):
            names |= {"test_recordings.py", "test_replay.py"}
        if path in shared or path in skills or (recording and skill):
            names |= {"test_skill_recordings.py", "test_skill_replay.py"}
        if path.suffix != ".py" or path.is_relative_to(integration):
            continue
        for prefix, guard in RELATED_GUARDS.items():
            if path.is_relative_to(prefix):
                tests.add(Path("backend") / guard)
        if path.is_relative_to(unit):
            if path.name.startswith("test_") and path.is_file():
                tests.add(path)
        elif path.is_relative_to("backend/app") or path.is_relative_to("scripts"):
            names.add(f"test_{path.name}")
    tests.update(
        test
        for test in unit.rglob("test_*.py")
        if test.name in names and not test.is_relative_to(integration)
    )
    return sorted(str(test.relative_to("backend")) for test in tests)


def run_checks(checks: Iterable[Check], base: str) -> None:
    """Run the checks side by side, then show the output and the fix of every failed one."""

    def run(check: Check) -> tuple[Check, float, subprocess.CompletedProcess[str]]:
        started = time.monotonic()
        result = subprocess.run(
            shlex.split(check.command.replace("BASE", base)),
            cwd=check.directory,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        return check, time.monotonic() - started, result

    failed = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for done in as_completed([pool.submit(run, check) for check in checks]):
            check, seconds, result = done.result()
            print(f"{'실패' if result.returncode else '통과'} {check.name} ({seconds:.0f}초)")
            if result.returncode:
                failed.append(f"  {check.name}: {check.fix}")
                print(result.stdout)
    if failed:
        raise SystemExit("\n".join(["고치는 방법", *failed]))


def check_push(remote: str) -> None:
    base, files = pushed_files(remote)
    checks = [
        check
        for check in CHECKS
        if check.changed is not None and any(re.search(check.changed, file) for file in files)
    ]
    sources = sorted(
        str(path.relative_to("frontend"))
        for path in map(Path, files)
        if path.is_relative_to("frontend")
        and path.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs"}
        and path.is_file()
    )
    if sources:
        command = shlex.join(["bun", "run", "eslint", "--", *sources])
        checks.append(ESLINT._replace(command=command))
    run_checks(checks, base)
    tests = related_tests(files)
    if len(tests) + len(sources) > MOST_RELATED_FILES:
        print("관련 테스트가 많아 push 전에는 정적 검사만 했습니다. 테스트는 CI가 모두 돌립니다.")
        return
    if tests:
        subprocess.run([*shlex.split(UV), "pytest", "-q", *tests], cwd="backend", check=True)
    if sources:
        related = ["bun", "run", "vitest", "related", "--run", "--passWithNoTests", *sources]
        subprocess.run(related, cwd="frontend", check=True)


def print_fixes() -> None:
    """Print the fixes of the CI steps that failed, read from the `steps` of the job."""
    steps = json.loads(os.environ["STEPS"])
    for check in CHECKS:
        if steps.get(check.name, {}).get("outcome") == "failure":
            print(f"- 고치는 방법({check.name}): `{check.fix}`")


def main(argument: str) -> None:
    os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
    if argument == "--fixes":
        print_fixes()
    elif argument == "--all":
        run_checks([GUARDS, *CHECKS], branch_start("origin", "HEAD"))
    elif argument == "--full":
        run_checks([*FULL_SUITES, *CHECKS], branch_start("origin", "HEAD"))
    else:
        check_push(argument)


if __name__ == "__main__":
    main(sys.argv[1])
