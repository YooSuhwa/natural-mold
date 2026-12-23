"""Concurrent E2E ownership and diagnosis across worktrees."""

from __future__ import annotations

import fcntl
import os
import select
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import e2e_runner_cleanup as cleanup
import e2e_runner_process as process
import e2e_runner_runtime as runtime
import e2e_test_runner as runner
from postgres_runner_runtime import OwnedContainer

from tests.test_e2e_runner_lifecycle import (
    _install_common_fakes,
    _manifest_section,
    _resources,
    _write_receipt,
)


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize(
    "change", ["departed", "lost_new", "lost_original", "before_error", "after_error"]
)
def test_removal_preserves_every_container_present_at_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, partial: bool, change: str
) -> None:
    resources = _resources(tmp_path)
    initial = {"foreign"}
    if change == "departed":
        initial.add("finished")
    resources.before_containers = initial
    active = {"foreign", "new", "id"}
    removed: list[str] = []
    snapshots = 0

    def inventory() -> set[str]:
        nonlocal snapshots
        snapshots += 1
        if partial and snapshots == 1:
            return initial
        if change == ("after_error" if removed else "before_error"):
            raise OSError("private")
        return active.copy()

    def remove(owner: OwnedContainer, **_kwargs: object) -> bool:
        assert owner.container_id == "id"
        removed.append(owner.container_id)
        active.remove(owner.container_id)
        if change == "lost_new":
            active.remove("new")
        if change == "lost_original":
            active.remove("foreign")
        return True

    def command(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(argv, 0, "id", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(runtime, "docker_baseline_ids", inventory)
    monkeypatch.setattr(runtime, "docker_ids", inventory)
    monkeypatch.setattr(runtime, "cleanup_container", remove)
    for module in (runtime, cleanup):
        monkeypatch.setattr(module, "cleanup_run_root", lambda *_args: True)
        monkeypatch.setattr(module, "verify_container_absence", lambda _owner: (True, True, True))
        monkeypatch.setattr(module, "run_command", command)
    monkeypatch.setattr(cleanup, "ports_have_no_listener", lambda _ports: True)
    if partial:
        monkeypatch.setattr(runtime, "_prepare_run_root", lambda: (tmp_path, tmp_path.stat()))
        monkeypatch.setattr(runtime, "ensure_image", lambda: None)
        monkeypatch.setattr(runtime, "build_docker_env", lambda _password: {})
        monkeypatch.setattr(runtime, "build_docker_run_argv", lambda _owner: ["docker", "run"])
        monkeypatch.setattr(runtime, "inspect_identity", lambda _id: None)
        with pytest.raises(runtime.ProvisioningError) as failure:
            runtime.provision_resources("scripted", "scripted-full")
        result = failure.value.cleanup
    else:
        result = cleanup.cleanup_resources(resources, True, "scripted")
    assert removed == ["id"]
    assert result["foreign_containers_preserved"] is (change == "departed")


@pytest.mark.parametrize("blocked", [3100, 8101])
def test_cleanup_reports_only_the_port_that_is_still_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, blocked: int
) -> None:
    resources = _resources(tmp_path)
    monkeypatch.setattr(runtime, "docker_ids", lambda: {"foreign"})
    monkeypatch.setattr(runtime, "cleanup_container", lambda *_a, **_kw: True)
    monkeypatch.setattr(cleanup, "verify_container_absence", lambda _owner: (True, True, True))
    monkeypatch.setattr(cleanup, "cleanup_run_root", lambda *_args: True)
    monkeypatch.setattr(
        cleanup, "run_command", lambda argv, **_kw: subprocess.CompletedProcess(argv, 0, "", "")
    )
    monkeypatch.setattr(cleanup, "ports_have_no_listener", lambda ports: blocked not in ports)
    clock = iter([0.0, 6.0, 12.0, 18.0])
    monkeypatch.setattr(
        cleanup, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None)
    )
    result = cleanup.cleanup_resources(resources, True, "scripted")
    assert result["backend_port_removed"] is (blocked != 8101)
    assert result["frontend_port_removed"] is (blocked != 3100)


def test_runner_holds_port_claim_from_preflight_through_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_common_fakes(monkeypatch, tmp_path)
    assert tmp_path == process.LOCK_ROOT
    ports = (3100, 8101)
    seen: list[str] = []

    def probe(stage: str) -> None:
        for port in ports:
            path = tmp_path / f"moldy-e2e-{os.getuid()}-{port}.lock"
            with path.open("a") as lock, pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(stage)

    def check(_ports: tuple[int, ...]) -> None:
        probe("preflight")

    def fail_selection(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("playwright_list_failed")

    def teardown(*_args: object) -> dict[str, bool | None]:
        probe("cleanup")
        return {**runner.empty_cleanup(), "foreign_containers_preserved": True}

    monkeypatch.setattr(runner, "assert_ports_available", check)
    monkeypatch.setattr(runner, "run_owned_process", fail_selection)
    monkeypatch.setattr(runner, "cleanup_resources", teardown)
    manifest, code = runner._run("scripted", "scripted-smoke", ())
    assert code == 1
    assert manifest["failure_reason"] == "playwright_list_failed"
    assert seen == ["preflight", "cleanup"]
    for port in ports:
        with (tmp_path / f"moldy-e2e-{os.getuid()}-{port}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_runner_keeps_original_failure_on_incomplete_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_common_fakes(monkeypatch, tmp_path)

    def fail_selection(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("playwright_list_failed")

    monkeypatch.setattr(runner, "run_owned_process", fail_selection)
    monkeypatch.setattr(
        runner,
        "cleanup_resources",
        lambda *_args: {**runner.empty_cleanup(), "foreign_containers_preserved": False},
    )
    manifest, code = runner._run("scripted", "scripted-smoke", ())
    assert code == 1
    assert manifest["failure_reason"] == "cleanup_failed"
    assert manifest["failure_before_cleanup"] == "playwright_list_failed"


def test_same_ports_are_exclusive_across_processes_and_released_after_kill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use separate processes and working directories with a shared lock directory."""
    monkeypatch.setattr(process, "LOCK_ROOT", tmp_path)
    child_dir = tmp_path / "peer"
    child_dir.mkdir()
    child_code = """
import sys
from contextlib import ExitStack
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import e2e_runner_process as process
process.LOCK_ROOT = Path(sys.argv[2])
with ExitStack() as claims:
    process.lock_ports(claims, (8101, 3100))
    print("claimed", flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen(
        [sys.executable, "-c", child_code, str(Path(process.__file__).parent), str(tmp_path)],
        cwd=child_dir,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as peer:
        try:
            assert peer.stdout is not None
            assert select.select([peer.stdout], [], [], 10)[0]
            assert peer.stdout.readline().strip() == "claimed"
            for port in (3100, 8101):
                path = tmp_path / f"moldy-e2e-{os.getuid()}-{port}.lock"
                with path.open("r+") as lock, pytest.raises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with ExitStack() as distinct:
                process.lock_ports(distinct, (3200, 8201))
        finally:
            peer.kill()
            peer.wait(timeout=5)

    for port in (3100, 8101):
        path = tmp_path / f"moldy-e2e-{os.getuid()}-{port}.lock"
        with path.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_port_claim_rejects_replaced_lock_and_releases_partial_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    monkeypatch.setattr(process, "LOCK_ROOT", tmp_path)
    target = tmp_path / "unrelated"
    target.write_text("untouched")
    target.chmod(0o600)
    path = tmp_path / f"moldy-e2e-{os.getuid()}-8101.lock"
    if link == "symlink":
        path.symlink_to(target)
    else:
        path.hardlink_to(target)
    with pytest.raises((OSError, RuntimeError)), ExitStack() as claims:
        process.lock_ports(claims, (3100, 8101))
    with (tmp_path / f"moldy-e2e-{os.getuid()}-3100.lock").open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert target.read_text() == "untouched"


def test_late_foreign_listener_prevents_server_start_and_retains_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_common_fakes(monkeypatch, tmp_path)
    launched: list[str] = []

    def preflight(_ports: tuple[int, ...]) -> None:
        if launched:
            raise RuntimeError("lane_port_unavailable")

    def launch(
        argv: list[str], *, cwd: Path, env: dict[str, str], stdout_path: Path, stderr_path: Path
    ) -> process.ProcessResult:
        launched.append("list" if "--list" in argv else "execution")
        _write_receipt(argv, stdout_path, stderr_path, tmp_path)
        return process.ProcessResult(0, True)

    monkeypatch.setattr(runner, "assert_ports_available", preflight)
    monkeypatch.setattr(runner, "run_owned_process", launch)
    monkeypatch.setattr(
        runner,
        "cleanup_resources",
        lambda *_args: {
            **runner.empty_cleanup(),
            "foreign_containers_preserved": True,
            "backend_port_removed": False,
        },
    )
    manifest, code = runner._run("scripted", "scripted-smoke", ())
    assert launched == ["list"]
    assert code == 1
    assert manifest["failure_reason"] == "cleanup_failed"
    assert manifest["failure_before_cleanup"] == "lane_port_unavailable"
    assert not manifest["owned_backend"]
    assert not manifest["owned_frontend"]


@pytest.mark.parametrize("step", ["before", "remove", "after"])
def test_unexpected_interruption_cannot_abandon_remaining_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    class Interrupted(BaseException):
        pass

    resources = _resources(tmp_path)
    calls: list[str] = []

    def observe() -> set[str]:
        stage = "after" if "remove" in calls else "before"
        calls.append(stage)
        if step == stage:
            raise Interrupted
        return {"foreign"}

    def remove(_owner: OwnedContainer, **_kwargs: object) -> bool:
        calls.append("remove")
        if step == "remove":
            raise Interrupted
        return True

    monkeypatch.setattr(runtime, "docker_ids", observe)
    monkeypatch.setattr(runtime, "cleanup_container", remove)
    monkeypatch.setattr(cleanup, "verify_container_absence", lambda _owner: (True, True, True))
    monkeypatch.setattr(
        cleanup, "run_command", lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, "", "")
    )
    monkeypatch.setattr(cleanup, "cleanup_run_root", lambda *_args: calls.append("root") or True)
    monkeypatch.setattr(cleanup, "ports_have_no_listener", lambda _ports: True)
    receipt = cleanup.cleanup_resources(resources, True, "scripted")
    assert calls == ["before", "remove", "after", "root"]
    assert receipt["cleanup_run_root_removed"]
    assert not runner.cleanup_passed(receipt, resources_acquired=True)


def test_late_proxy_collision_stops_launch_and_still_removes_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_common_fakes(monkeypatch, tmp_path)
    monkeypatch.setenv("E2E_PROTECTED_HTTPS", "1")
    monkeypatch.setattr(runner, "build_lane_environment", lambda *_a: {"E2E_PROTECTED_HTTPS": "1"})
    monkeypatch.setattr(runner, "start_browser", lambda *_a: {})
    monkeypatch.setattr(runner, "secrets_from_environment", lambda *_a, **_kw: ())
    monkeypatch.setattr(runner, "selection_environment", lambda *_a: {})
    launches: list[str] = []
    removals: list[str] = []

    def check(ports: tuple[int, ...]) -> None:
        if launches and 8443 in ports:
            raise RuntimeError("lane_port_unavailable")

    def fake_process(
        argv: list[str], *, cwd: Path, env: dict[str, str], stdout_path: Path, stderr_path: Path
    ) -> process.ProcessResult:
        launches.append("list" if "--list" in argv else "execution")
        _write_receipt(argv, stdout_path, stderr_path, tmp_path)
        return process.ProcessResult(0, True)

    def remove(owner: OwnedContainer, initial: set[str]) -> tuple[bool, bool]:
        removals.append(owner.name)
        assert initial == {"foreign"}
        return True, False

    monkeypatch.setattr(runner, "assert_ports_available", check)
    monkeypatch.setattr(runner, "run_owned_process", fake_process)
    monkeypatch.setattr(runner, "remove_owned_container", remove)
    manifest, code = runner._run("scripted", "scripted-smoke", ())
    assert launches == ["list"]
    assert code == 1
    assert removals == ["moldy-browser-run123"]
    assert manifest["failure_before_cleanup"] == "lane_port_unavailable"
    result = _manifest_section(manifest, "cleanup")
    assert result["foreign_containers_preserved"] is False
    assert result["proxy_port_removed"] is False
    assert result["process_group_stopped"] is True
