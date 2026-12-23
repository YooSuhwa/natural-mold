"""The backend coverage gate measures the parallel CI suite in its one run."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import run_coverage_gate
from check_coverage_baseline import CoverageContractError

from tests.test_coverage_governance import (
    _coverage_repo,
    _git,
    _write_measurement_report,
)


def test_backend_coverage_runner_measures_suite_with_xdist_workers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given CI's worker count, the one measured run is the parallel suite itself."""
    repo, _ = _coverage_repo(tmp_path, "backend")
    measured: list[tuple[list[str], dict[str, str] | None]] = []

    def measure(argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
        _write_measurement_report("backend", argv, env)
        measured.append((argv, env))

    monkeypatch.delenv(run_coverage_gate.GATE_UV_ENVIRONMENT_NAME, raising=False)
    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda _command: "/fixture/uv")
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", measure)

    run_coverage_gate.run_gate("backend", repo, workers=4)

    assert len(measured) == 1
    argv, env = measured[0]
    assert argv[:7] == ["/fixture/uv", "run", "pytest", "-n", "4", "--dist=worksteal", "--cov=app"]
    assert env is not None and Path(env["COVERAGE_FILE"]).parent == Path(env["TMPDIR"]).parent


@pytest.mark.parametrize(("kind", "workers"), [("frontend", 4), ("backend", 0)])
def test_coverage_runner_rejects_invalid_worker_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, workers: int
) -> None:
    repo, _ = _coverage_repo(tmp_path, kind)
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", pytest.fail)

    with pytest.raises(CoverageContractError, match="workers"):
        run_coverage_gate.run_gate(kind, repo, workers=workers)


def _run_unit_shard(tests: Path) -> tuple[int, str, str]:
    """Run shard 1 in two workers and return the exit code, the output and the run summary."""
    summary = tests / "summary.md"
    summary.touch()
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-n", "2", "-p", "tests.unit_shard_plugin"]
        + ["--unit-shard=1", f"--unit-receipt={tests / 'receipt.json'}"]
        + ["--rootdir", str(tests), "-c", os.devnull, str(tests)],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "GITHUB_STEP_SUMMARY": str(summary),
            "MOLDY_UNIT_TIMINGS": str(tests / "timings.json"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout, summary.read_text()


def test_unit_shard_loads_only_its_own_files(tmp_path: Path) -> None:
    from tests.unit_shard_plugin import UnitShard

    names = [f"test_trial_{number}.py" for number in range(8)]
    tests = tmp_path / "tests"
    tests.mkdir()
    (tmp_path / "outside.py").touch()
    shards = [UnitShard(number, tests / "receipt.json", tests) for number in (1, 2, 3, 4)]
    own = [
        [name for name in names if not shard.pytest_ignore_collect(tests / name)]
        for shard in shards
    ]
    assert sorted(sum(own, [])) == names
    for name in names:
        passing = "def test_passes():\n    pass\n"
        (tests / name).write_text(passing if name in own[0] else "import nosuchmodule\n")

    code, output, _ = _run_unit_shard(tests)

    assert code == 0, output
    receipt = json.loads((tests / "receipt.json").read_text())
    assert receipt["files"] == own[0]
    assert receipt["executed"] == [f"{name}::test_passes" for name in own[0]]


def test_unit_shard_leaves_no_receipt_when_a_selected_test_never_ran(tmp_path: Path) -> None:
    (tmp_path / "test_trial_1.py").write_text(
        "def test_runs():\n    pass\ndef test_lost():\n    pass\n"
    )
    (tmp_path / "conftest.py").write_text(
        "def pytest_runtest_protocol(item):\n    return item.name == 'test_lost' or None\n"
    )

    code, output, _ = _run_unit_shard(tmp_path)

    assert code != 0, output
    assert not (tmp_path / "receipt.json").exists()


def test_failed_unit_test_is_named_once_while_the_run_goes_on(tmp_path: Path) -> None:
    for number in range(8):
        (tmp_path / f"test_trial_{number}.py").write_text(
            "import os\n"
            "def test_fails():\n"
            "    seen = {'GITHUB_STEP_SUMMARY', 'MOLDY_UNIT_TIMINGS'} & os.environ.keys()\n"
            "    assert seen, 'tests see neither file'\n"
        )

    code, output, summary = _run_unit_shard(tmp_path)

    assert code != 0
    during, _, details = output.partition("= FAILURES =")
    failed = [line for line in during.splitlines() if line.startswith("FAILED ")]
    assert failed and f"{len(failed)} failed" in details
    assert len(set(failed)) == len(failed)
    assert all(line.endswith("AssertionError: tests see neither file") for line in failed)
    errors = [line for line in output.splitlines() if line.startswith("::error::")]
    assert errors == [f"::error::{failed[0]}"]
    assert failed[0] in summary


def test_module_that_cannot_be_imported_is_named_on_the_run_page(tmp_path: Path) -> None:
    (tmp_path / "test_trial_1.py").write_text("import nosuchmodule\n")

    code, output, summary = _run_unit_shard(tmp_path)

    assert code != 0
    failure = "FAILED test_trial_1.py - ModuleNotFoundError: No module named 'nosuchmodule'"
    assert output.splitlines().count(f"::error::{failure}") == 1
    assert failure in summary


def test_failed_run_ends_with_its_exit_code(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="exit code 3"):
        run_coverage_gate._run_measurement(
            [sys.executable, "-c", "raise SystemExit(3)"], cwd=tmp_path
        )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({}, ""),
        ({"files": []}, "loaded by no shard: tests/authz/test_b.py"),
        (
            {"files": ["tests/authz/test_b.py", "tests/test_a.py"]},
            "loaded by 2 shards: tests/test_a",
        ),
        (
            {"files": ["tests/authz/test_b.py", "tests/test_c.py"]},
            "not tracked by Git: tests/test_c",
        ),
        ({"executed": ["a", "b"]}, "run 2 times: a"),
        ({"executed": []}, "two ran no tests"),
        ({"commit": "old"}, "two tested another commit: old"),
    ],
)
def test_combined_unit_shards_load_every_tracked_test_file_once(
    tmp_path: Path, change: dict[str, object], message: str
) -> None:
    from combine_backend_coverage import verified_test_count

    backend = tmp_path / "backend"
    for name in (
        *("test_a.py", "authz/test_b.py", "conftest.py"),
        *("external/test_provider.py", "authz/test_i09_tls_lane.py"),
    ):
        (backend / "tests" / name).parent.mkdir(parents=True, exist_ok=True)
        (backend / "tests" / name).touch()
    _git(backend, "init", "-q")
    _git(backend, "add", ".")
    first = {"files": ["tests/test_a.py"], "executed": ["a"], "commit": "head"}
    second = {"files": ["tests/authz/test_b.py"], "executed": ["b"], "commit": "head", **change}
    for shard, receipt in {"one": first, "two": second}.items():
        (tmp_path / shard).mkdir()
        (tmp_path / shard / "receipt.json").write_text(json.dumps(receipt))
    shards = [tmp_path / "one", tmp_path / "two"]
    if not message:
        assert verified_test_count(shards, "head", backend) == 2
    else:
        with pytest.raises(CoverageContractError, match=message):
            verified_test_count(shards, "head", backend)


def test_backend_shards_combine_distinct_lines_and_require_both_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from combine_backend_coverage import merge_coverage
    from coverage import CoverageData

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "app"
    source.mkdir()
    (source / "example.py").write_text("a = 1\nb = 2\nc = 3\n")
    (source / "__init__.py").touch()
    config = Path(__file__).resolve().parents[1] / "quality/shard.coveragerc"
    report = tmp_path / "result.json"
    shards = [tmp_path / "one", tmp_path / "two"]
    for shard, lines in zip(shards, [{1, 2}, {2, 3}], strict=True):
        shard.mkdir()
        data = CoverageData(basename=str(shard / "coverage.db"))
        data.add_lines({"app/example.py": lines, "app/__init__.py": {1}})
        data.write()
    merge_coverage(shards, config, report)
    totals = json.loads(report.read_text())["totals"]
    assert (totals["covered_lines"], totals["num_statements"]) == (3, 3)
    data.add_lines({"app/example.py": {4}})
    data.write()
    with pytest.raises(CoverageContractError, match="two measured line 4 of app/example.py"):
        merge_coverage(shards, config, report)
    (shards[1] / "coverage.db").unlink()
    with pytest.raises(CoverageContractError, match="empty or missing coverage"):
        merge_coverage(shards, config, report)


def test_frontend_shard_leaves_its_blob_without_judging_the_partial_coverage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, _ = _coverage_repo(tmp_path, "frontend")
    commands: list[list[str]] = []

    def measure(argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
        commands.append(argv)
        prefix = "--outputFile.blob="
        blob = next(value for value in argv if value.startswith(prefix)).removeprefix(prefix)
        Path(blob).write_text("blob")

    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda _command: "/fixture/bun")
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", measure)
    monkeypatch.setattr(run_coverage_gate, "check_frontend", pytest.fail)

    run_coverage_gate.run_gate("frontend", repo, shard=3, artifact=tmp_path / "artifact")

    head = _git(repo, "rev-parse", "HEAD")
    assert [path.name for path in (tmp_path / "artifact").iterdir()] == [f"{head}-3.json"]
    assert "--shard=3/3" in commands[0] and "--coverage" in commands[0]


@pytest.mark.parametrize(("kind", "shard"), [("frontend", 0), ("frontend", 4), ("backend", 5)])
def test_shard_outside_the_split_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, shard: int
) -> None:
    repo, _ = _coverage_repo(tmp_path, kind)
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", pytest.fail)

    with pytest.raises(CoverageContractError, match="index 1 through"):
        run_coverage_gate.run_gate(kind, repo, shard=shard, artifact=tmp_path / "artifact")


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (["head-1.json", "head-2.json", "head-3.json"], ""),
        (["head-1.json", "head-3.json"], r"missing Vitest shards: \['head-2.json'\]"),
        (["head-1.json", "head-2.json", "old-3.json"], r"unexpected: \['old-3.json'\]"),
    ],
)
def test_combined_frontend_run_requires_every_shard_of_this_commit(
    tmp_path: Path, names: list[str], message: str
) -> None:
    from combine_frontend_coverage import require_every_shard

    for name in names:
        (tmp_path / name).touch()
    if not message:
        require_every_shard(tmp_path, "head")
    else:
        with pytest.raises(CoverageContractError, match=message):
            require_every_shard(tmp_path, "head")


@pytest.mark.parametrize(
    ("ran", "success", "message"),
    [
        (["src/a.test.ts", "scripts/b.spec.mjs"], True, ""),
        (["src/a.test.ts"], True, "never run: scripts/b.spec.mjs"),
        (["src/a.test.ts", "scripts/b.spec.mjs", "src/a.test.ts"], True, "run 2 times: src/a"),
        (["src/a.test.ts", "scripts/b.spec.mjs", "src/c.test.ts"], True, "not tracked by Git"),
        (["src/a.test.ts", "scripts/b.spec.mjs"], False, "contains a failure"),
        (["src/a.test.ts", "scripts/b.spec.mjs", "empty"], True, "no tests in"),
    ],
)
def test_combined_frontend_run_covers_every_tracked_test_file_once(
    tmp_path: Path, ran: list[str], success: bool, message: str
) -> None:
    from combine_frontend_coverage import verified_test_count

    frontend = tmp_path / "frontend"
    tracked = ["src/a.test.ts", "scripts/b.spec.mjs", "src/a.ts", "e2e/login.spec.ts"]
    for name in tracked:
        (frontend / name).parent.mkdir(parents=True, exist_ok=True)
        (frontend / name).touch()
    _git(frontend, "init", "-q")
    _git(frontend, "add", ".")
    results = [
        {"name": str(frontend / name), "assertionResults": [{}] if name != "empty" else []}
        for name in ran
    ]
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps({"testResults": results, "success": success, "numTotalTests": len(results)})
    )
    if not message:
        assert verified_test_count(report, frontend) == 2
    else:
        with pytest.raises(CoverageContractError, match=message):
            verified_test_count(report, frontend)
