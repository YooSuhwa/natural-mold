"""Adversarial cleanup contracts for the PostgreSQL lifecycle runner."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))

import postgres_runner_cleanup  # noqa: E402
import postgres_runner_runtime as runtime  # noqa: E402
from postgres_manifest_io import cleanup_receipt_succeeded  # noqa: E402
from postgres_runner_cleanup import CleanupContext, cleanup_scenario_resources  # noqa: E402
from postgres_runner_runtime import OwnedContainer  # noqa: E402


class _SecretCleanupFailure(BaseException):
    """Adversarial teardown interruption carrying content that must not escape."""


@pytest.mark.parametrize("failure", ["container", "verify", "label", "root", "docker", "process"])
def test_cleanup_continues_after_each_destructive_step_raises(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def result[T](name: str, value: T) -> T:
        calls.append(name)
        if failure == name:
            raise _SecretCleanupFailure("credential-canary")
        return value

    monkeypatch.setattr(
        postgres_runner_cleanup,
        "cleanup_container",
        lambda _owner: result("container", True),
    )
    monkeypatch.setattr(
        postgres_runner_cleanup,
        "verify_container_absence",
        lambda _owner: result("verify", (True, True, True)),
    )
    monkeypatch.setattr(
        postgres_runner_cleanup,
        "run_command",
        lambda argv, **_kwargs: result("label", subprocess.CompletedProcess(argv, 0, "", "")),
    )
    monkeypatch.setattr(
        postgres_runner_cleanup,
        "cleanup_run_root",
        lambda _path, _device, _inode: result("root", True),
    )
    monkeypatch.setattr(
        postgres_runner_cleanup, "docker_ids", lambda: result("docker", {"foreign"})
    )
    monkeypatch.setattr(
        postgres_runner_cleanup, "process_groups_stopped", lambda: result("process", True)
    )
    run_root = tmp_path / "run"
    run_root.mkdir()
    metadata = run_root.stat()
    context = CleanupContext(
        owner=OwnedContainer("owner", "run", "container"),
        owner_token="owner",
        run_root=run_root,
        root_device=metadata.st_dev,
        root_inode=metadata.st_ino,
        before_ids={"foreign"},
    )

    receipt = cleanup_scenario_resources(context)

    assert calls == ["container", "verify", "label", "root", "docker", "process"]
    assert cleanup_receipt_succeeded(receipt) is False
    assert "credential-canary" not in json.dumps(receipt)


@pytest.mark.parametrize(("status", "output"), [(1, ""), (0, "unexpected\n")])
def test_baseline_rejects_failed_or_malformed_snapshot(
    monkeypatch: pytest.MonkeyPatch, status: int, output: str
) -> None:
    monkeypatch.setattr(
        runtime,
        "run_command",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, status, output, ""),
    )
    with pytest.raises(runtime.RunnerError):
        runtime.docker_baseline_ids()


@pytest.mark.parametrize("kind", ["document", "fga-test"])
@pytest.mark.parametrize("finished", [True, False])
def test_wait_for_short_jobs_before_recording_all_remaining_neighbors(
    monkeypatch: pytest.MonkeyPatch, kind: str, finished: bool
) -> None:
    stable, job, late = "1" * 64, "2" * 64, "3" * 64
    reads = 0

    def snapshot(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal reads
        assert argv[:2] == ["docker", "ps"]
        reads += 1
        output = f'{stable}\tpermanent\t""\n'
        if reads == 1 or not finished:
            output += f'{job}\tmoldy-{kind}-{"a" * 32}\t""\n'
        if reads > 1:
            output += f'{late}\tneighbor\t""\n'
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(runtime, "run_command", snapshot)
    monkeypatch.setattr(runtime.time, "sleep", lambda _delay: None)
    assert runtime.docker_baseline_ids() == ({stable, late} if finished else {stable, job, late})
    assert 1 < reads <= 30


@pytest.mark.parametrize("resolve_by_name", [True, False])
def test_never_remove_a_peer_even_if_its_name_matches(
    monkeypatch: pytest.MonkeyPatch, resolve_by_name: bool
) -> None:
    peer_id = "a" * 64
    run_id = "b" * 24
    owner = OwnedContainer(
        "c" * 64, run_id, f"moldy-e2e-{run_id}", None if resolve_by_name else peer_id
    )

    def inspect(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert argv[:2] == ["docker", "inspect"]
        output = peer_id if argv[-1] == owner.name else f"{peer_id} {'d' * 64}"
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(runtime, "run_command", inspect)
    assert not runtime.cleanup_container(owner)
