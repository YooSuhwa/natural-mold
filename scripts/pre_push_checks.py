"""Run the fast checks on this machine before the full suites run in CI.

CHECKS is the only list of them: which changed files need a check, how it runs and how to fix what
it finds. A row without a pattern is too slow for every push. The pre-push hook runs the rows that
match the pushed files and then the related tests, `bun run check` runs every row, and a CI step
whose id is the name of a row gets the fix of that row in the run summary. `bun run test:related`
runs only the related tests, for the changes that are not committed yet.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

RELATED_GUARDS = {
    "backend/app/marketplace/": "tests/test_marketplace_publication_boundary.py",
}
MOST_RELATED_TESTS = 30
MOST_FRONTEND_SOURCES = 60
MOST_TESTS_FOR_ONE_WORKER = 10
NO_TESTS_RAN = 5
PYTHON_FOLDERS = ("backend/app/", "backend/scripts/", "backend/tests/", "scripts/")
IMPORT = re.compile(r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+)?import[ \t]+(\([^)]*\)|.+)", re.M)
MODULE_IN_TEXT = re.compile(r"\b(?:app|scripts|tests)(?:\.\w+)+|(?<=load_module\(\")\w+")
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


def file_names(*arguments: str) -> set[str]:
    names = subprocess.check_output(["git", *arguments, "-z"])
    return {os.fsdecode(name) for name in names.split(b"\0") if name}


def changed_files(old: str, *new: str) -> set[str]:
    """Name every file that differs, including deleted files and both names of a moved one."""
    return file_names("diff", "--name-only", "--no-renames", old, *new)


def edited_files() -> set[str]:
    """Name the files that are not committed yet, or those of the branch when there are none."""
    files = changed_files("HEAD") | file_names("ls-files", "--others", "--exclude-standard")
    if not files:
        print("커밋하지 않은 변경이 없어 브랜치에서 바뀐 파일을 모두 봅니다.", flush=True)
        files = changed_files(branch_start("origin", "HEAD"), "HEAD")
    return files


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


def named_tests(files: set[str], tests: Iterable[Path]) -> set[Path]:
    """Return the changed tests and those named after a changed module or model recording."""
    unit = Path("backend/tests")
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
    paths, names = set(), set()
    for path in map(Path, files):
        recording = path.is_relative_to(contracts) and path.suffix == ".json"
        skill = path.is_relative_to(contracts / "recorded/skill_evaluation")
        if path in shared or (recording and not skill):
            names |= {"test_recordings.py", "test_replay.py"}
        if path in shared or path in skills or (recording and skill):
            names |= {"test_skill_recordings.py", "test_skill_replay.py"}
        if path.suffix != ".py":
            continue
        for prefix, guard in RELATED_GUARDS.items():
            if path.is_relative_to(prefix):
                paths.add(Path("backend") / guard)
        if path.is_relative_to(unit):
            paths.add(path)
        elif path.is_relative_to("backend/app") or path.is_relative_to("scripts"):
            names.add(f"test_{path.name}")
    return {test for test in tests if test in paths or test.name in names}


def module_name(path: Path) -> str:
    """Return the name that a test imports a Python file by."""
    root = "backend" if path.is_relative_to("backend") else "scripts"
    return ".".join(path.relative_to(root).with_suffix("").parts).removesuffix(".__init__")


def used_names(source: str) -> set[str]:
    """Return the dotted names that a test imports, patches or loads."""
    names = set(MODULE_IN_TEXT.findall(source))
    for package, imported in IMPORT.findall(source):
        names |= {f"{package}.{name}".strip(".") for name in re.findall(r"[\w.]+", imported)}
    return names


def committed_tests() -> dict[Path, str]:
    """Read the unit tests from Git at once. Opening them one by one can take half a minute."""
    tests = [":(glob)backend/tests/**/test_*.py", ":!backend/tests/integration"]
    archive = subprocess.check_output(["git", "archive", "HEAD", "--", *tests])
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return {
            Path(member.name): file.read().decode()
            for member in tar
            if (file := tar.extractfile(member))
        }


def tests_of_modules(files: set[str]) -> list[set[Path]]:
    """Return the tests that use each changed Python file."""
    users: dict[str, set[Path]] = {
        module_name(Path(file)): set()
        for file in files
        if file.startswith(PYTHON_FOLDERS) and file.endswith(".py")
    }
    for test, source in committed_tests().items() if users else ():
        for name in used_names(source):
            while name and name not in users:
                name = name.rpartition(".")[0]
            if name:
                users[name].add(test)
    return list(users.values())


def related_tests(files: set[str]) -> list[str]:
    """Return the backend tests that use the changed files, the closest ones first.

    Edited tests come first. Then a changed module shares one point among the tests that use it, so
    its own test comes before the hundreds of tests that only pass through a common module. Small
    files win a tie: they tend to test that module alone, and they are quick.
    """
    tests = {
        path
        for path in Path("backend/tests").rglob("test_*.py")
        if not path.is_relative_to("backend/tests/integration")
    }
    points = dict.fromkeys(named_tests(files, tests), 1.0)
    for sharing in tests_of_modules(files):
        for test in sharing & tests:
            points[test] = points.get(test, 0) + 1 / len(sharing)

    def distance(test: Path) -> tuple[bool, float, int, Path]:
        return str(test) not in files, -points[test], test.stat().st_size, test

    return [str(test.relative_to("backend")) for test in sorted(points, key=distance)]


def frontend_sources(files: set[str]) -> list[str]:
    return sorted(
        str(path.relative_to("frontend"))
        for path in map(Path, files)
        if path.is_relative_to("frontend")
        and path.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs"}
        and path.is_file()
    )


def run_related_tests(files: set[str]) -> None:
    """Run the tests closest to the changed files and leave the others to CI."""
    tests, sources = related_tests(files), frontend_sources(files)
    suites = []
    if closest := tests[:MOST_RELATED_TESTS]:
        workers = "-n 4 --dist worksteal" if len(closest) > MOST_TESTS_FOR_ONE_WORKER else ""
        pytest = [*shlex.split(f"{UV} pytest -q {workers}"), *closest]
        suites.append(("backend", pytest, "cd backend && uv run pytest 파일::테스트"))
    if len(tests) > len(closest):
        print(
            f"관련 테스트 {len(tests)}개 파일 중 가장 가까운 {len(closest)}개만 돌립니다. "
            "나머지는 CI가 돌립니다.",
            flush=True,
        )
    if len(sources) > MOST_FRONTEND_SOURCES:
        print("바뀐 프론트엔드 파일이 많아 Vitest는 CI가 모두 돌립니다.", flush=True)
    elif sources:
        vitest = ["bun", "run", "vitest", "related", "--run", "--passWithNoTests", *sources]
        suites.append(("frontend", vitest, "cd frontend && bun run vitest run 파일"))
    failed = [
        f"  {again}"
        for directory, command, again in suites
        if subprocess.run(command, cwd=directory).returncode not in {0, NO_TESTS_RAN}
    ]
    if failed:
        raise SystemExit("\n".join(["고친 뒤 실패한 테스트만 다시 돌리세요", *failed]))
    if not tests and not sources:
        print("여기서 돌릴 관련 테스트가 없습니다. 전체 테스트는 PR의 CI가 돌립니다.")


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
    if sources := frontend_sources(files):
        command = shlex.join(["bun", "run", "eslint", "--", *sources])
        checks.append(ESLINT._replace(command=command))
    run_checks(checks, base)
    run_related_tests(files)


def print_fixes() -> None:
    """Print the fixes of the CI steps that failed, read from the `steps` of the job."""
    steps = json.loads(os.environ["STEPS"])
    for check in CHECKS:
        if steps.get(check.name, {}).get("outcome") == "failure":
            print(f"- 고치는 방법({check.name}): `{check.fix}`")


def main(argument: str) -> None:
    for name in ("PYTHONDONTWRITEBYTECODE", "PYTHONHOME", "VIRTUAL_ENV"):
        os.environ.pop(name, None)
    if argument == "--fixes":
        print_fixes()
    elif argument == "--all":
        run_checks([GUARDS, *CHECKS], branch_start("origin", "HEAD"))
    elif argument == "--full":
        run_checks([*FULL_SUITES, *CHECKS], branch_start("origin", "HEAD"))
    elif argument == "--related":
        run_related_tests(edited_files())
    else:
        check_push(argument)


if __name__ == "__main__":
    main(sys.argv[1])
