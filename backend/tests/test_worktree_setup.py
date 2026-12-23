"""Worktree setup shares the main checkout's data, and each worktree runs its own Git hooks."""

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "worktree-setup.sh"
HOOKS = sorted(path for path in (REPO / ".husky").iterdir() if path.is_file())


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / "Moldy's main"
    work = tmp_path / "work tree"
    subprocess.run(["/usr/bin/git", "init", "-q", main], check=True)
    subprocess.run(
        [
            "/usr/bin/git",
            "-C",
            main,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
            "--allow-empty",
        ],
        check=True,
    )
    subprocess.run(
        ["/usr/bin/git", "-C", main, "worktree", "add", "-q", "--detach", work], check=True
    )
    for root in (work, main):
        (root / "backend").mkdir()
    (main / "backend/.env").write_text("FIXTURE=main")
    return main, work


def test_worktree_setup_shares_targets_and_preserves_local_env(checkout: tuple[Path, Path]) -> None:
    main, work = checkout
    (work / "backend/.env").write_text("FIXTURE=work")
    for _ in range(2):
        subprocess.run(["/bin/bash", SCRIPT], cwd=work, check=True)
    for name in (".env", "data"):
        assert (work / "backend" / name).is_symlink()
        assert (work / "backend" / name).samefile(main / "backend" / name)
    assert [p.read_text() for p in (work / "backend").glob(".env.bak-*")] == ["FIXTURE=work"]


@pytest.mark.parametrize("symlink", [False, True])
def test_divergent_store_requires_reconciliation(
    checkout: tuple[Path, Path], symlink: bool
) -> None:
    main, work = checkout
    store = work / "backend/data"
    artifact_dir = main / "other" if symlink else store
    artifact_dir.mkdir()
    (artifact_dir / "artifact").write_text("preserved")
    if symlink:
        store.symlink_to(artifact_dir)
    result = subprocess.run(["/bin/bash", SCRIPT], cwd=work, check=False)
    assert result.returncode != 0
    assert (store / "artifact").read_text() == "preserved"
    assert not (work / "backend/.env").exists()


def git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(["/usr/bin/git", *args], cwd=cwd, text=True).strip()


@pytest.mark.parametrize("path_from_the_tool", [False, True], ids=["husky", "absolute-path"])
def test_push_runs_the_hook_of_its_own_worktree_after_setup(
    checkout: tuple[Path, Path], tmp_path: Path, path_from_the_tool: bool
) -> None:
    main, work = checkout
    git(main, "config", "core.hooksPath", ".husky/_")
    if path_from_the_tool:
        git(main, "config", "extensions.worktreeConfig", "true")
        git(work, "config", "--worktree", "core.hooksPath", str(main / ".husky/_"))
    hook = work / ".husky/pre-push"
    hook.parent.mkdir()
    hook.write_text("#!/bin/sh\npwd > pushed\n")
    hook.chmod(0o755)
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))

    git(work, "push", "-q", str(remote), "HEAD:refs/heads/before")
    assert not (work / "pushed").exists()
    subprocess.run(["/bin/bash", SCRIPT], cwd=work, check=True)
    git(work, "push", "-q", str(remote), "HEAD:refs/heads/after")

    assert Path((work / "pushed").read_text().strip()).samefile(work)
    assert git(main, "config", "core.hooksPath") == ".husky/_"


@pytest.mark.parametrize("hook", HOOKS, ids=lambda hook: hook.name)
def test_git_can_start_each_hook_by_itself(hook: Path) -> None:
    assert os.access(hook, os.X_OK), f"Git skips a hook it cannot execute: chmod +x {hook}"
    assert hook.read_text().startswith("#!")


def test_commit_asks_for_the_missing_packages(tmp_path: Path) -> None:
    result = subprocess.run(
        [REPO / ".husky/pre-commit"], cwd=tmp_path, check=False, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "bun install" in result.stderr
