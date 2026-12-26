"""Run the pre-push entry point against the ref records supplied by Git."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.script_modules import load_module

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/pre_push_checks.py"
CHECKS = load_module("pre_push_checks").CHECKS
ZERO = "0" * 40

EVERY_FILE = {"comments", "docs"}
PYTHON = EVERY_FILE | {"ruff", "format", "types"}
APP = PYTHON | {"authz", "rooms", "runtime-dependencies", "tool-gateway"}
FRONTEND = EVERY_FILE | {
    "i18n",
    "design-system",
    "frontend-architecture",
    "type-safety",
    "e2e-hygiene",
    "chat-contract",
}
SAMPLE_TEST = "uv run --locked --extra dev pytest -q tests/test_sample.py"
RECORDING_TESTS = SAMPLE_TEST.replace(
    "test_sample.py", "llm_contract/test_recordings.py tests/llm_contract/test_replay.py"
)
SKILL_TESTS = "tests/llm_contract/test_skill_recordings.py tests/llm_contract/test_skill_replay.py"
SKILL_COMMAND = SAMPLE_TEST.replace("tests/test_sample.py", SKILL_TESTS)


@dataclass(frozen=True)
class Clone:
    """A clone with one module, its test and one page, where uv and bun only take notes."""

    root: Path

    def git(self, *args: str) -> str:
        return subprocess.check_output(["/usr/bin/git", *args], cwd=self.root, text=True).strip()

    def commit(self, files: dict[str, str | None]) -> str:
        """Write the files, delete those without content and return the new commit."""
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content) if content is not None else path.unlink()
        self.git("add", ".")
        self.git("-c", "core.hooksPath=/dev/null", "commit", "-qm", "change")
        return self.git("rev-parse", "HEAD")

    def push(self, refs: str, main: str = "", failing: str = "") -> tuple[set[str], str]:
        """Return the names of the checks and the other commands that ran, and the output."""
        calls = self.root.parent / "calls"
        calls.write_text("")
        result = subprocess.run(
            ["/bin/sh", str(REPO / ".husky/pre-push"), "origin"],
            cwd=self.root,
            env={
                **os.environ,
                "CAPTURE": str(calls),
                "FAILING": failing or "nothing",
                "GIT_DIR": str(self.root / ".git"),
                "GIT_WORK_TREE": str(self.root),
                "PATH": f"{self.root.parent / 'bin'}:{os.environ['PATH']}",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            input=refs,
            text=True,
            capture_output=True,
        )
        output = result.stdout + result.stderr
        assert result.returncode == bool(failing), output
        names = {check.command.replace("BASE", main): check.name for check in CHECKS}
        return {names.get(call, call) for call in calls.read_text().splitlines()}, output


@pytest.fixture
def clone(tmp_path: Path) -> Clone:
    (tmp_path / "bin").mkdir()
    for tool in ("uv", "bun"):
        stub = tmp_path / "bin" / tool
        stub.write_text(
            '#!/bin/sh\n[ -z "${GIT_DIR+x}${GIT_WORK_TREE+x}${PYTHONDONTWRITEBYTECODE+x}" ] '
            f'|| exit 9\necho "{tool} $*" >> "$CAPTURE"\n'
            'case "$*" in *"$FAILING"*) echo "sample.py:1: found a problem"; exit 1;; esac\n'
        )
        stub.chmod(0o755)
    project = Clone(tmp_path / "clone")
    project.root.mkdir()
    project.git("init", "-q", "-b", "main")
    project.git("config", "user.name", "Test")
    project.git("config", "user.email", "test@example.test")
    main = project.commit(
        {
            "scripts/pre_push_checks.py": SCRIPT.read_text(),
            "backend/app/sample.py": "answer = 1\n",
            "backend/tests/test_sample.py": "answer = 1\n",
            "backend/tests/llm_contract/test_recordings.py": "answer = 1\n",
            "backend/tests/llm_contract/test_replay.py": "answer = 1\n",
            "backend/tests/llm_contract/test_skill_recordings.py": "answer = 1\n",
            "backend/tests/llm_contract/test_skill_replay.py": "answer = 1\n",
            "frontend/src/example.ts": "answer = 1\n",
        }
    )
    project.git("update-ref", "refs/remotes/origin/main", main)
    project.git("checkout", "-q", "-b", "topic")
    return project


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        pytest.param({"docs/guide.md": "text\n"}, EVERY_FILE, id="document"),
        pytest.param({"backend/app/sample.py": "answer = 2\n"}, APP | {SAMPLE_TEST}, id="module"),
        pytest.param(
            {"backend/app/marketplace/example.py": "answer = 2\n"},
            APP
            | {SAMPLE_TEST.replace("test_sample.py", "test_marketplace_publication_boundary.py")},
            id="marketplace module",
        ),
        pytest.param({"backend/app/sample.py": None}, APP | {SAMPLE_TEST}, id="deleted module"),
        pytest.param(
            {"backend/vendor/skillevaluator-1.5.0/SHA256SUMS": "changed\n"},
            EVERY_FILE | {"skill-grader"},
            id="pinned skill grader",
        ),
        pytest.param(
            {"backend/tests/test_sample.py": "answer = 2\n"}, PYTHON | {SAMPLE_TEST}, id="test"
        ),
        pytest.param({"backend/tests/test_sample.py": None}, PYTHON, id="deleted test"),
        pytest.param(
            {"backend/tests/llm_contract/recorded/stream.json": "{}\n"},
            EVERY_FILE | {RECORDING_TESTS},
            id="recorded answer",
        ),
        pytest.param(
            {"backend/tests/llm_contract/recorded/skill_evaluation/example.json": "{}\n"},
            EVERY_FILE | {SKILL_COMMAND},
            id="skill recording",
        ),
        pytest.param(
            {"backend/scripts/record_skill_evaluation.py": "answer = 2\n"},
            PYTHON | {"runtime-dependencies", SKILL_COMMAND},
            id="skill recorder",
        ),
        pytest.param(
            {"backend/tests/llm_contract/skill_cases.py": "answer = 2\n"},
            PYTHON | {SKILL_COMMAND},
            id="skill examples",
        ),
        pytest.param(
            {"backend/tests/llm_contract/skill_replay.py": "answer = 2\n"},
            PYTHON | {SKILL_COMMAND},
            id="skill replay",
        ),
        pytest.param(
            {"backend/scripts/record_llm_contract.py": "answer = 2\n"},
            PYTHON | {"runtime-dependencies", f"{RECORDING_TESTS} {SKILL_TESTS}"},
            id="shared skill and chat recorder",
        ),
        pytest.param(
            {"frontend/src/example.ts": "answer = 2\n"},
            FRONTEND
            | {
                "rooms",
                "bun run eslint -- src/example.ts",
                "bun run vitest related --run --passWithNoTests src/example.ts",
            },
            id="page",
        ),
        pytest.param({"frontend/src/example.ts": None}, FRONTEND | {"rooms"}, id="deleted page"),
    ],
)
def test_push_runs_what_the_changed_files_need(
    clone: Clone, changes: dict[str, str | None], expected: set[str]
) -> None:
    main = clone.git("rev-parse", "main")
    tip = clone.commit(changes)
    ran, _ = clone.push(f"refs/heads/topic {tip} refs/heads/topic {ZERO}\n", main)
    assert ran == expected


def test_push_of_nothing_that_is_checked_out_runs_nothing(clone: Clone) -> None:
    tip = clone.commit({"backend/app/sample.py": "answer = 2\n"})
    clone.git("checkout", "-q", "main")
    deleted = f"(delete) {ZERO} refs/heads/old {tip}\n"
    tag = f"refs/tags/v1 {tip} refs/tags/v1 {ZERO}\n"
    another_branch = f"refs/heads/topic {tip} refs/heads/topic {ZERO}\n"
    assert clone.push(deleted + tag + another_branch)[0] == set()


def test_trailing_whitespace_stops_the_push_before_the_checks(clone: Clone) -> None:
    tip = clone.commit({"backend/app/sample.py": "answer = 2 \n"})
    refs = f"refs/heads/topic {tip} refs/heads/topic {ZERO}\n"
    ran, output = clone.push(refs, failing="everything")
    assert ran == set()
    assert "backend/app/sample.py:1: trailing whitespace." in output


def test_changes_that_came_from_main_are_not_checked_again(clone: Clone) -> None:
    pushed = clone.commit({"docs/guide.md": "text\n"})
    clone.git("checkout", "-q", "main")
    main = clone.commit({"backend/app/sample.py": "answer = 2 \n"})
    clone.git("update-ref", "refs/remotes/origin/main", main)
    clone.git("checkout", "-q", "topic")
    clone.git("-c", "core.hooksPath=/dev/null", "merge", "-q", "--no-edit", "main")
    merged = clone.git("rev-parse", "HEAD")
    assert clone.push(f"refs/heads/topic {merged} refs/heads/topic {pushed}\n", main)[0] == set()

    tip = clone.commit({"backend/tests/test_sample.py": "answer = 3\n"})
    ran, _ = clone.push(f"refs/heads/topic {tip} refs/heads/topic {pushed}\n", main)
    assert ran == PYTHON | {SAMPLE_TEST}


def test_many_related_tests_are_left_to_ci(clone: Clone) -> None:
    main = clone.git("rev-parse", "main")
    tip = clone.commit({f"backend/tests/test_{n}.py": "answer = 1\n" for n in range(61)})
    ran, output = clone.push(f"refs/heads/topic {tip} refs/heads/topic {ZERO}\n", main)
    assert ran == PYTHON
    assert "테스트는 CI가" in output


def test_every_failed_check_is_shown_with_its_fix(clone: Clone) -> None:
    main = clone.git("rev-parse", "main")
    tip = clone.commit({"backend/app/sample.py": "answer = 2\n"})
    refs = f"refs/heads/topic {tip} refs/heads/topic {ZERO}\n"
    ran, output = clone.push(refs, main, failing="check_changed_python")
    assert ran == APP
    assert output.count("sample.py:1: found a problem") == 2
    fixes = {check.name: check.fix for check in CHECKS}
    assert f"format: {fixes['format']}" in output
    assert f"types: {fixes['types']}" in output
    assert fixes["ruff"] not in output


def test_ci_summary_names_the_fix_of_each_failed_step() -> None:
    outcomes = {"ruff": "failure", "types": "success", "format": "failure", "base": "failure"}
    steps = {name: {"outcome": outcome} for name, outcome in outcomes.items()}
    summary = subprocess.run(
        [sys.executable, SCRIPT, "--fixes"],
        env={**os.environ, "STEPS": json.dumps(steps)},
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    fixes = {check.name: check.fix for check in CHECKS}
    assert [line.partition(": ")[2] for line in summary.splitlines()] == [
        f"`{fixes['ruff']}`",
        f"`{fixes['format']}`",
    ]


def test_older_branch_without_the_checks_is_pushed_with_a_notice(tmp_path: Path) -> None:
    subprocess.run(["/usr/bin/git", "init", "-q", tmp_path], check=True)
    result = subprocess.run(
        ["/bin/sh", str(REPO / ".husky/pre-push"), "origin"],
        cwd=tmp_path,
        input="",
        check=True,
        capture_output=True,
        text=True,
    )
    assert "건너뜁니다" in result.stderr
