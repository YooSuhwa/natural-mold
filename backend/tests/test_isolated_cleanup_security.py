"""Identity-bound root and manifest cleanup behaviors."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER = REPO_ROOT / "scripts" / "run-isolated-command.sh"
CLEANUP_HELPER = REPO_ROOT / "scripts" / "cleanup-isolated-root.py"
MANIFEST_HELPER = REPO_ROOT / "scripts" / "isolated-manifest.py"


def _load_cleanup_helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("isolated_cleanup_security", CLEANUP_HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_manifest_helper(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(MANIFEST_HELPER.parent))
    spec = importlib.util.spec_from_file_location("isolated_manifest_security", MANIFEST_HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cleanup_reports_root_recreated_after_expected_inode_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = _load_cleanup_helper()
    root = tmp_path / ".moldy-test-run.fixture"
    root.mkdir()
    expected = helper.read_identity(root)
    original_rmdir = helper.os.rmdir

    def recreate_after_remove(name: str, *, dir_fd: int | None = None) -> None:
        original_rmdir(name, dir_fd=dir_fd)
        if name.startswith(helper.QUARANTINE_PREFIX):
            os.mkdir(root.name, dir_fd=dir_fd)

    monkeypatch.setattr(helper.os, "rmdir", recreate_after_remove)

    result = helper.cleanup_owned_root(root, expected)
    monkeypatch.setattr(helper.os, "rmdir", original_rmdir)

    try:
        assert result == "root_recreated"
        assert root.is_dir()
    finally:
        if root.is_dir():
            shutil.rmtree(root)


@pytest.mark.parametrize("kind", ["existing", "symlink"])
def test_manifest_unsafe_initial_path_fails_before_child_and_preserves_bytes(
    tmp_path: Path, kind: str
) -> None:
    manifest = tmp_path / "manifest.json"
    target = tmp_path / "target.json"
    target.write_text("preserve-me")
    if kind == "existing":
        manifest.write_text("preserve-me")
    else:
        manifest.symlink_to(target)
    marker = tmp_path / "child-ran"

    result = subprocess.run(
        [
            "/bin/bash",
            str(RUNNER),
            "--cwd",
            "backend",
            "--",
            sys.executable,
            "-c",
            f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "MOLDY_CLEANUP_MANIFEST": str(manifest)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 74
    assert not marker.exists()
    assert target.read_text() == "preserve-me"
    if kind == "existing":
        assert manifest.read_text() == "preserve-me"
    else:
        assert manifest.is_symlink()


def test_manifest_replacement_during_child_is_preserved_and_finalize_fails(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    replacement = "replacement-must-survive"
    code = (
        f"import pathlib; path=pathlib.Path({str(manifest)!r}); "
        f"path.unlink(); path.write_text({replacement!r})"
    )

    result = subprocess.run(
        ["/bin/bash", str(RUNNER), "--cwd", "backend", "--", sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env={**os.environ, "MOLDY_CLEANUP_MANIFEST": str(manifest)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 74
    assert manifest.read_text() == replacement
    assert "removed" not in result.stdout


def test_manifest_verify_rejects_ctime_change_when_device_and_inode_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = _load_manifest_helper(monkeypatch)
    manifest = tmp_path / "manifest.json"
    parent_identity, file_identity = helper.prepare_manifest(manifest)
    original_stat = helper.os.stat

    def stat_with_reused_inode(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        *,
        dir_fd: int | None = None,
        follow_symlinks: bool = True,
    ) -> os.stat_result | SimpleNamespace:
        metadata = original_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        if path == manifest.name and dir_fd is not None and not follow_symlinks:
            return SimpleNamespace(
                st_ctime_ns=metadata.st_ctime_ns + 1,
                st_dev=metadata.st_dev,
                st_ino=metadata.st_ino,
                st_mode=metadata.st_mode,
                st_nlink=metadata.st_nlink,
                st_uid=metadata.st_uid,
            )
        return metadata

    monkeypatch.setattr(helper.os, "stat", stat_with_reused_inode)

    with pytest.raises(OSError, match="identity changed"):
        helper.verify_manifest(manifest, parent_identity, file_identity)


def test_manifest_finalize_rejects_a_name_swapped_after_the_last_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = _load_manifest_helper(monkeypatch)
    manifest = tmp_path / "manifest.json"
    parent_identity, file_identity = helper.prepare_manifest(manifest)
    displaced = tmp_path / "displaced.json"
    real_fsync = helper.os.fsync

    def swap_name_after_parent_fsync(descriptor: int) -> None:
        real_fsync(descriptor)
        if helper._identity(helper.os.fstat(descriptor)) == parent_identity:
            manifest.rename(displaced)
            manifest.write_bytes(b"substituted")
            manifest.chmod(0o600)

    monkeypatch.setattr(helper.os, "fsync", swap_name_after_parent_fsync)

    with pytest.raises(OSError, match="identity changed"):
        helper.finalize_manifest(manifest, parent_identity, file_identity, b"payload")

    assert manifest.read_bytes() == b"substituted"
    assert displaced.read_bytes() == b"payload"


@pytest.mark.parametrize("mode", [0o660, 0o666])
def test_manifest_that_others_may_write_is_never_filled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int
) -> None:
    helper = _load_manifest_helper(monkeypatch)
    manifest = tmp_path / "manifest.json"
    parent_identity, _ = helper.prepare_manifest(manifest)
    manifest.chmod(mode)
    file_identity = helper._file_identity(manifest.stat())

    with pytest.raises(OSError, match="identity changed"):
        helper.verify_manifest(manifest, parent_identity, file_identity)
    with pytest.raises(OSError, match="identity changed"):
        helper.finalize_manifest(manifest, parent_identity, file_identity, b"payload")

    assert manifest.read_bytes() == b""


def test_manifest_success_is_private_regular_json(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"

    result = subprocess.run(
        ["/bin/bash", str(RUNNER), "--cwd", "backend", "--", "true"],
        cwd=REPO_ROOT,
        env={**os.environ, "MOLDY_CLEANUP_MANIFEST": str(manifest)},
        capture_output=True,
        text=True,
        check=False,
    )

    payload = json.loads(manifest.read_text())
    assert result.returncode == 0
    assert payload["cleanup"] == "removed"
    assert manifest.stat().st_mode & 0o777 == 0o600


def test_manifest_untrusted_parent_fails_before_child(tmp_path: Path) -> None:
    parent = tmp_path / "untrusted"
    parent.mkdir()
    parent.chmod(0o777)
    manifest = parent / "manifest.json"
    marker = tmp_path / "child-ran"

    result = subprocess.run(
        [
            "/bin/bash",
            str(RUNNER),
            "--cwd",
            "backend",
            "--",
            sys.executable,
            "-c",
            f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "MOLDY_CLEANUP_MANIFEST": str(manifest)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 74
    assert not manifest.exists()
    assert not marker.exists()
