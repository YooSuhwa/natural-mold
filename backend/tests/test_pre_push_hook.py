"""Run the pre-push entry point against the ref records supplied by Git."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_pre_push_checks_only_changed_branch_tests(tmp_path: Path) -> None:
    git_bin = shutil.which("git")
    assert git_bin is not None

    def git(*args: str) -> str:
        return subprocess.check_output([git_bin, *args], cwd=tmp_path, text=True).strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.test")
    (tmp_path / "scripts").mkdir()
    shutil.copy(REPO / "scripts/pre_push_checks.py", tmp_path / "scripts")
    git("add", ".")
    git("-c", "core.hooksPath=/dev/null", "commit", "-qm", "base")
    old = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", old)
    for path in ["backend/tests/test_sample.py", "frontend/src/example.ts"]:
        file = tmp_path / path
        file.parent.mkdir(parents=True)
        file.write_text("answer = 42\n")
    git("add", ".")
    git("-c", "core.hooksPath=/dev/null", "commit", "-qm", "change")
    tip = git("rev-parse", "HEAD")
    zero = "0" * len(tip)
    log = tmp_path / "calls"
    for tool in ("uv", "bun"):
        stub = tmp_path / tool
        stub.write_text(
            '#!/bin/sh\n[ -z "${GIT_DIR+x}${GIT_WORK_TREE+x}" ] || exit 9\n'
            f'echo "{tool} $*" >> "$CAPTURE"\n'
        )
        stub.chmod(0o755)
    environment = {
        **os.environ,
        "CAPTURE": str(log),
        "GIT_DIR": str(tmp_path / ".git"),
        "GIT_WORK_TREE": str(tmp_path),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }

    def push(refs: str) -> None:
        subprocess.run(
            ["/bin/sh", str(REPO / ".husky/pre-push"), "origin"],
            cwd=tmp_path,
            env=environment,
            input=refs,
            text=True,
            check=True,
        )

    push(f"(delete) {zero} refs/heads/topic {tip}\nrefs/tags/v1 {tip} refs/tags/v1 {zero}\n")
    assert not log.exists()
    push(f"refs/heads/topic {tip} refs/heads/topic {zero}\n")
    assert log.read_text().splitlines() == [
        "uv run --locked --extra dev ruff check -- tests/test_sample.py",
        "uv run --locked --extra dev pytest -q tests/test_sample.py",
        "bun run eslint -- src/example.ts",
        "bun run vitest related --run --passWithNoTests src/example.ts",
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
