"""Worktree setup only shares the main checkout's environment and artifact store."""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "worktree-setup.sh"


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
