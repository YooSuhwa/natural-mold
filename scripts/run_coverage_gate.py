"""Measure coverage in one isolated workspace and enforce the reviewed floor."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from check_coverage_baseline import (
    CoverageContractError,
    baseline_source_commit,
    check_backend,
    check_frontend,
)
from project_gate_toolchain import resolve_provenance, verify_provenance

FRONTEND_COVERAGE_DIRECTORY = "MOLDY_VITEST_COVERAGE_DIRECTORY"
GATE_UV_ENVIRONMENT_NAME = "MOLDY_GATE_UV"
ISOLATED_RUN_ROOT_ENVIRONMENT_NAME = "MOLDY_TEST_RUN_ROOT"
ISOLATED_RUN_ROOT_PREFIX = ".moldy-test-run."
SHARDS = {"backend": 4, "frontend": 3}
OUTSIDE_UNIT_SHARDS = ("tests/external", "tests/authz/test_i09_tls_lane.py")


def _run_measurement(argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
    result = subprocess.run(argv, cwd=cwd, env=env, check=False)
    if result.returncode:
        raise SystemExit(f"tests ended with exit code {result.returncode}")


def _require_fresh_report(path: Path) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError as error:
        raise CoverageContractError("coverage measurement did not create a fresh report") from error
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_nlink != 1
        or metadata.st_uid != os.geteuid()
        or metadata.st_size == 0
    ):
        raise CoverageContractError("coverage measurement did not create a fresh report")


def _backend_uv() -> str:
    """Return the reviewed gate uv path, or PATH lookup for standalone execution."""
    configured = os.environ.get(GATE_UV_ENVIRONMENT_NAME)
    if configured is None:
        fallback = shutil.which("uv")
        if fallback is None:
            raise RuntimeError("uv is required for backend coverage")
        return fallback
    uv = Path(configured)
    try:
        metadata = uv.lstat()
    except OSError as error:
        raise RuntimeError("MOLDY_GATE_UV must name an executable absolute path") from error
    unsafe_mode = metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    if (
        not uv.is_absolute()
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid not in {0, os.geteuid()}
        or unsafe_mode
        or not os.access(uv, os.X_OK)
    ):
        raise RuntimeError("MOLDY_GATE_UV must name an executable absolute path")
    return str(uv)


def _coverage_temp_parent() -> Path | None:
    """Bind coverage artifacts to the wrapper-owned root when one is active."""
    configured = os.environ.get(ISOLATED_RUN_ROOT_ENVIRONMENT_NAME)
    if configured is None:
        return None
    root = Path(configured)
    try:
        metadata = root.lstat()
        canonical = root.resolve(strict=True)
        active_temp = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).resolve(strict=True)
        parent = root.parent.resolve(strict=True)
    except OSError as error:
        raise CoverageContractError("isolated coverage root is invalid") from error
    system_temp = (
        canonical.parent
        if active_temp == canonical or canonical in active_temp.parents
        else active_temp
    )
    if (
        not root.is_absolute()
        or parent != system_temp
        or canonical.parent != system_temp
        or canonical.name != root.name
        or not root.name.startswith(ISOLATED_RUN_ROOT_PREFIX)
        or not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_mode & 0o077
    ):
        raise CoverageContractError("isolated coverage root is invalid")
    return canonical


def run_gate(
    kind: str,
    repo_root: Path,
    *,
    workers: int | None = None,
    shard: int | None = None,
    artifact: Path | None = None,
) -> None:
    if (shard is None) != (artifact is None) or (
        shard is not None and not 1 <= shard <= SHARDS[kind]
    ):
        raise CoverageContractError(
            f"{kind} shards require an artifact directory and index 1 through {SHARDS[kind]}"
        )
    if workers is not None and (kind != "backend" or workers < 1):
        raise CoverageContractError("parallel coverage workers apply only to the backend")
    baseline = repo_root / kind / "quality/coverage-baseline.json"
    source_commit = baseline_source_commit(baseline, kind)
    provenance = resolve_provenance(source_commit, repo_root)
    with tempfile.TemporaryDirectory(
        prefix=f"moldy-{kind}-coverage-", dir=_coverage_temp_parent()
    ) as temporary:
        report_root = Path(temporary)
        if kind == "backend":
            report = report_root / "coverage.json"
            pytest_temp_root = report_root / "tmp"
            pytest_base_temp = report_root / "pytest"
            pytest_temp_root.mkdir(mode=0o700)
            environment = dict(os.environ)
            environment["TMPDIR"] = str(pytest_temp_root)
            environment["COVERAGE_FILE"] = str(report_root / ".coverage")
            uv = _backend_uv()
            parallel = [] if workers is None else ["-n", str(workers), "--dist=worksteal"]
            coverage_args = [f"--cov-report=json:{report}"]
            if shard is not None:
                report = report_root / ".coverage"
                coverage_args = [
                    "-p",
                    "tests.unit_shard_plugin",
                    "-rfEsxX",
                    *(f"--ignore={path}" for path in OUTSIDE_UNIT_SHARDS),
                    f"--unit-shard={shard}",
                    f"--unit-receipt={report_root / 'receipt.json'}",
                    "--cov-report=",
                ]
            _run_measurement(
                [
                    uv,
                    "run",
                    "pytest",
                    *parallel,
                    "--cov=app",
                    "--cov-config=quality/shard.coveragerc",
                    f"--basetemp={pytest_base_temp}",
                    *coverage_args,
                ],
                cwd=repo_root / "backend",
                env=environment,
            )
        else:
            report = report_root / "coverage-summary.json"
            bun = shutil.which("bun")
            if bun is None:
                raise RuntimeError("bun is required for frontend coverage")
            env = dict(os.environ)
            env[FRONTEND_COVERAGE_DIRECTORY] = str(report_root)
            timings = env.pop("MOLDY_VITEST_TIMINGS", None)
            reporters = (
                ["--reporter=default", "--reporter=json", f"--outputFile.json={timings}"]
                if timings
                else []
            )
            if shard is not None:
                report = report_root / "blob.json"
                reporters = [
                    "--reporter=default",
                    "--reporter=blob",
                    f"--outputFile.blob={report}",
                    f"--shard={shard}/{SHARDS[kind]}",
                ]
            _run_measurement(
                [
                    bun,
                    "run",
                    "--cwd",
                    str(repo_root / "frontend"),
                    "vitest",
                    "--coverage",
                    "--run",
                    *reporters,
                ],
                cwd=repo_root,
                env=env,
            )
        verify_provenance(provenance, repo_root)
        _require_fresh_report(report)
        verify_provenance(provenance, repo_root)
        if artifact is not None and kind == "frontend":
            artifact.mkdir()
            shutil.copyfile(report, artifact / f"{provenance.head_sha}-{shard}.json")
        elif artifact is not None:
            receipt = report_root / "receipt.json"
            _require_fresh_report(receipt)
            data = json.loads(receipt.read_text())
            data["commit"] = provenance.head_sha
            artifact.mkdir()
            shutil.copyfile(report, artifact / "coverage.db")
            (artifact / "receipt.json").write_text(json.dumps(data))
        elif kind == "backend":
            check_backend(baseline, report)
        else:
            check_frontend(baseline, report)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=("backend", "frontend"))
    parser.add_argument(
        "--workers",
        type=int,
        help="backend only: measure with pytest-xdist so one run is both suite and gate",
    )
    parser.add_argument("--shard", type=int)
    parser.add_argument("--artifact", type=Path)
    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parent.parent
    run_gate(
        args.kind,
        repo_root,
        workers=args.workers,
        shard=args.shard,
        artifact=args.artifact,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
