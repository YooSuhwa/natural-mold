from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import run_coverage_gate
from check_coverage_baseline import (
    CoverageContractError,
    check_backend,
    check_frontend,
    check_update,
)
from repository_provenance import ProvenanceError, resolve_provenance


def _write(path: Path, value: dict[str, object]) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_backend_coverage_accepts_reviewed_exact_counts(tmp_path: Path) -> None:
    baseline = _write(
        tmp_path / "baseline.json",
        {
            "schema_version": 2,
            "source_commit": "a" * 40,
            "allowed_drop_points": 0.5,
            "measurement_command": "uv run pytest --cov=app --cov-report=json",
            "metric": "line",
            "covered": 80,
            "total": 100,
            "minimum_percent": 80.0,
        },
    )
    report = _write(
        tmp_path / "report.json", {"totals": {"covered_lines": 80, "num_statements": 100}}
    )

    assert check_backend(baseline, report)["line"].covered == 80


def test_backend_coverage_may_fall_half_a_point_and_no_further(tmp_path: Path) -> None:
    baseline = _write(
        tmp_path / "baseline.json",
        {
            "schema_version": 2,
            "source_commit": "a" * 40,
            "allowed_drop_points": 0.5,
            "measurement_command": "uv run pytest --cov=app --cov-report=json",
            "metric": "line",
            "covered": 80,
            "total": 100,
            "minimum_percent": 80.0,
        },
    )
    report = _write(
        tmp_path / "report.json", {"totals": {"covered_lines": 795, "num_statements": 1000}}
    )
    assert check_backend(baseline, report)["line"].percent == 79.5
    stricter = {**json.loads(baseline.read_text()), "allowed_drop_points": 0.4}
    with pytest.raises(CoverageContractError, match=r"fell more than 0\.4 points"):
        check_backend(_write(tmp_path / "stricter.json", stricter), report)

    _write(report, {"totals": {"covered_lines": 794, "num_statements": 1000}})
    with pytest.raises(
        CoverageContractError,
        match=r"line coverage fell more than 0\.5 points .*\(actual=794/1000, floor=80/100\)",
    ):
        check_backend(baseline, report)


def test_backend_coverage_allows_new_denominator_at_same_ratio(tmp_path: Path) -> None:
    baseline = _write(
        tmp_path / "baseline.json",
        {
            "schema_version": 2,
            "source_commit": "a" * 40,
            "measurement_command": "uv run pytest --cov=app --cov-report=json",
            "allowed_drop_points": 0.5,
            "metric": "line",
            "covered": 80,
            "total": 100,
            "minimum_percent": 80.0,
        },
    )
    report = _write(
        tmp_path / "report.json", {"totals": {"covered_lines": 160, "num_statements": 200}}
    )

    assert check_backend(baseline, report)["line"].percent == 80.0


@pytest.mark.parametrize(
    ("covered", "total"),
    [(101, 100), (-1, 100), (1, -1), (1, 0)],
)
def test_backend_coverage_rejects_impossible_report_counts(
    tmp_path: Path, covered: int, total: int
) -> None:
    baseline = _write(
        tmp_path / "baseline.json",
        {
            "schema_version": 2,
            "source_commit": "a" * 40,
            "measurement_command": "uv run pytest --cov=app --cov-report=json",
            "allowed_drop_points": 0.5,
            "metric": "line",
            "covered": 80,
            "total": 100,
            "minimum_percent": 80.0,
        },
    )
    report = _write(
        tmp_path / "report.json",
        {"totals": {"covered_lines": covered, "num_statements": total}},
    )

    with pytest.raises(CoverageContractError):
        check_backend(baseline, report)


@pytest.mark.parametrize(
    ("allowed_drop", "minimum"),
    [(0.6, 80.0), (None, 80.0), (0.5, 75.0)],
)
def test_coverage_rejects_larger_drop_or_arbitrary_floor(
    tmp_path: Path, allowed_drop: float | None, minimum: float
) -> None:
    baseline = _write(
        tmp_path / "baseline.json",
        {
            "schema_version": 2,
            "source_commit": "a" * 40,
            "allowed_drop_points": allowed_drop,
            "measurement_command": "uv run pytest --cov=app --cov-report=json",
            "metric": "line",
            "covered": 80,
            "total": 100,
            "minimum_percent": minimum,
        },
    )
    report = _write(
        tmp_path / "report.json", {"totals": {"covered_lines": 80, "num_statements": 100}}
    )

    with pytest.raises(CoverageContractError):
        check_backend(baseline, report)


def test_frontend_coverage_rejects_one_regressed_metric(tmp_path: Path) -> None:
    metric = {"covered": 80, "total": 100, "minimum_percent": 80.0}
    baseline = _write(
        tmp_path / "baseline.json",
        {
            "schema_version": 2,
            "source_commit": "a" * 40,
            "allowed_drop_points": 0.4,
            "measurement_command": "bun run vitest --coverage --run",
            "metrics": dict.fromkeys(("statements", "branches", "functions", "lines"), metric),
        },
    )
    report_metrics = {
        name: {"covered": 80, "total": 100}
        for name in ("statements", "branches", "functions", "lines")
    }
    report_metrics["branches"] = {"covered": 795, "total": 1000}
    report = _write(tmp_path / "summary.json", {"total": report_metrics})

    with pytest.raises(
        CoverageContractError,
        match=r"branches coverage fell more than 0\.4 points .*\(actual=795/1000, floor=80/100\)",
    ):
        check_frontend(baseline, report)


def test_tracked_baselines_accept_the_counts_they_record(tmp_path: Path) -> None:
    root = Path(__file__).parents[2]
    backend = root / "backend/quality/coverage-baseline.json"
    recorded = json.loads(backend.read_text(encoding="utf-8"))
    totals = {"covered_lines": recorded["covered"], "num_statements": recorded["total"]}
    report = _write(tmp_path / "report.json", {"totals": totals})
    assert check_backend(backend, report)["line"].percent == recorded["minimum_percent"]

    frontend = root / "frontend/quality/coverage-baseline.json"
    recorded = json.loads(frontend.read_text(encoding="utf-8"))["metrics"]
    result = check_frontend(frontend, _write(tmp_path / "summary.json", {"total": recorded}))
    assert {name: metric.percent for name, metric in result.items()} == {
        name: metric["minimum_percent"] for name, metric in recorded.items()
    }


@pytest.mark.parametrize("mutation", ["stale", "impossible"])
def test_tracked_frontend_baseline_rejects_stale_or_impossible_counts(
    tmp_path: Path, mutation: str
) -> None:
    tracked = Path(__file__).parents[2] / "frontend/quality/coverage-baseline.json"
    payload = json.loads(tracked.read_text(encoding="utf-8"))
    branches = payload["metrics"]["branches"]
    branches["covered"] = branches["covered"] - 2 if mutation == "stale" else branches["total"] + 1
    baseline = _write(tmp_path / "baseline.json", payload)
    report = _write(
        tmp_path / "coverage-summary.json",
        {
            "total": {
                name: {"covered": metric["covered"], "total": metric["total"]}
                for name, metric in payload["metrics"].items()
            }
        },
    )

    with pytest.raises(CoverageContractError, match="arbitrary or inconsistent"):
        check_frontend(baseline, report)


def test_coverage_cli_emits_machine_readable_counts(tmp_path: Path) -> None:
    baseline = _write(
        tmp_path / "baseline.json",
        {
            "schema_version": 2,
            "source_commit": "a" * 40,
            "measurement_command": "uv run pytest --cov=app --cov-report=json",
            "allowed_drop_points": 0.5,
            "metric": "line",
            "covered": 80,
            "total": 100,
            "minimum_percent": 80.0,
        },
    )
    report = _write(
        tmp_path / "report.json", {"totals": {"covered_lines": 80, "num_statements": 100}}
    )

    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).parents[2] / "scripts/check_coverage_baseline.py"),
            "backend",
            "--baseline",
            str(baseline),
            "--report",
            str(report),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert json.loads(result.stdout)["line"] == {"covered": 80, "total": 100, "percent": 80.0}


def _git(repo: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["/usr/bin/git", *arguments],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Coverage Test",
            "GIT_AUTHOR_EMAIL": "coverage@example.invalid",
            "GIT_COMMITTER_NAME": "Coverage Test",
            "GIT_COMMITTER_EMAIL": "coverage@example.invalid",
        },
    )
    return result.stdout.strip()


def _coverage_repo(tmp_path: Path, kind: str, *, source: str | None = None) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "tracked.txt").write_text("initial\n", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-qm", "initial")
    ancestor = _git(repo, "rev-parse", "HEAD")
    baseline_dir = repo / kind / "quality"
    baseline_dir.mkdir(parents=True)
    if kind == "backend":
        baseline: dict[str, object] = {
            "schema_version": 2,
            "source_commit": source or ancestor,
            "measurement_command": "uv run pytest --cov=app --cov-report=json",
            "allowed_drop_points": 0.5,
            "metric": "line",
            "covered": 80,
            "total": 100,
            "minimum_percent": 80.0,
        }
    else:
        metric = {"covered": 80, "total": 100, "minimum_percent": 80.0}
        baseline = {
            "schema_version": 2,
            "source_commit": source or ancestor,
            "measurement_command": "bun run vitest --coverage --run",
            "allowed_drop_points": 0.5,
            "metrics": {
                name: dict(metric) for name in ("statements", "branches", "functions", "lines")
            },
        }
    _write(baseline_dir / "coverage-baseline.json", baseline)
    _git(repo, "add", f"{kind}/quality/coverage-baseline.json")
    _git(repo, "commit", "-qm", "add baseline")
    return repo, ancestor


def _write_measurement_report(kind: str, argv: list[str], env: dict[str, str] | None) -> Path:
    if kind == "backend":
        report = Path(
            next(value.split(":", 1)[1] for value in argv if value.startswith("--cov-report"))
        )
        _write(report, {"totals": {"covered_lines": 80, "num_statements": 100}})
    else:
        assert env is not None
        report = Path(env[run_coverage_gate.FRONTEND_COVERAGE_DIRECTORY]) / "coverage-summary.json"
        _write(
            report,
            {
                "total": {
                    name: {"covered": 80, "total": 100}
                    for name in ("statements", "branches", "functions", "lines")
                }
            },
        )
    return report


@pytest.mark.parametrize("kind", ["backend", "frontend"])
def test_coverage_runner_accepts_older_ancestor_and_fresh_external_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    repo, ancestor = _coverage_repo(tmp_path, kind)
    monkeypatch.delenv(run_coverage_gate.GATE_UV_ENVIRONMENT_NAME, raising=False)
    calls: list[tuple[list[str], Path, dict[str, str] | None, Path]] = []

    def measure(argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
        report = _write_measurement_report(kind, argv, env)
        calls.append((argv, cwd, env, report))

    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda command: f"/fixture/{command}")
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", measure)

    run_coverage_gate.run_gate(kind, repo)

    argv, cwd, env, report = calls[0]
    assert _git(repo, "merge-base", "--is-ancestor", ancestor, "HEAD") == ""
    assert not report.is_relative_to(repo)
    assert not report.exists()
    if kind == "backend":
        assert argv[:4] == ["/fixture/uv", "run", "pytest", "--cov=app"]
        assert cwd == repo / "backend"
        assert env is not None
        temporary_root = Path(env["TMPDIR"])
        assert f"--basetemp={report.parent / 'pytest'}" in argv
        assert temporary_root == report.parent / "tmp"
        assert Path(env["COVERAGE_FILE"]) == report.parent / ".coverage"
        assert "-n" not in argv
        assert temporary_root.is_absolute()
        assert not temporary_root.is_relative_to(repo)
        assert not temporary_root.exists()
        assert not (repo / "backend/coverage.json").exists()
    else:
        assert argv == [
            "/fixture/bun",
            "run",
            "--cwd",
            str(repo / "frontend"),
            "vitest",
            "--coverage",
            "--run",
        ]
        assert "--" not in argv
        assert cwd == repo
        assert (
            env is not None
            and Path(env[run_coverage_gate.FRONTEND_COVERAGE_DIRECTORY]).is_absolute()
        )
        assert not (repo / "frontend/coverage").exists()


def test_coverage_runner_rejects_nonexistent_source_commit(tmp_path: Path) -> None:
    repo, _ = _coverage_repo(tmp_path, "backend", source="f" * 40)

    with pytest.raises(ProvenanceError, match="base_not_commit"):
        run_coverage_gate.run_gate("backend", repo)


def test_coverage_runner_rejects_nonancestor_source_commit(tmp_path: Path) -> None:
    repo, _ = _coverage_repo(tmp_path, "backend")
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    orphan = _git(repo, "commit-tree", tree, "-m", "orphan")
    baseline = repo / "backend/quality/coverage-baseline.json"
    payload = json.loads(baseline.read_text(encoding="utf-8"))
    payload["source_commit"] = orphan
    _write(baseline, payload)
    _git(repo, "add", "backend/quality/coverage-baseline.json")
    _git(repo, "commit", "-qm", "point at nonancestor")

    with pytest.raises(ProvenanceError, match="base_not_ancestor"):
        run_coverage_gate.run_gate("backend", repo)


def test_provenance_ignores_other_git_programs_and_git_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, source = _coverage_repo(tmp_path, "backend")
    head = _git(repo, "rev-parse", "HEAD")
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    marker = tmp_path / "shadow-ran"
    program = shadow / "git"
    program.write_text(f"#!/bin/sh\n/usr/bin/touch '{marker}'\nexit 99\n", encoding="utf-8")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", f"{shadow}:{os.environ['PATH']}")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "another-repository"))

    provenance = resolve_provenance(source, repo)

    assert provenance.head_sha == head
    assert not marker.exists()


def _set_floor(repo: Path, kind: str, percent: float, source: str) -> Path:
    path = repo / kind / "quality/coverage-baseline.json"
    baseline = json.loads(path.read_text(encoding="utf-8"))
    floor = baseline["metrics"]["branches"] if kind == "frontend" else baseline
    floor.update(covered=round(percent * 10), total=1000, minimum_percent=percent)
    baseline["source_commit"] = source
    return _write(path, baseline)


@pytest.mark.parametrize("kind", ["backend", "frontend"])
def test_coverage_floor_goes_up_only_with_a_measurement_from_main(
    tmp_path: Path, kind: str
) -> None:
    repo, _ = _coverage_repo(tmp_path, kind)
    on_main = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", on_main)
    _git(repo, "commit", "--allow-empty", "-qm", "work of a pull request")
    only_here = _git(repo, "rev-parse", "HEAD")

    check_update(_set_floor(repo, kind, 81, on_main), repo)
    with pytest.raises(CoverageContractError, match=r"must not go down from 80\.00% to 79\.90%"):
        check_update(_set_floor(repo, kind, 79.9, on_main), repo)
    with pytest.raises(CoverageContractError, match="it is not on main"):
        check_update(_set_floor(repo, kind, 81, only_here), repo)
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(CoverageContractError, match="cannot read the coverage floors"):
        check_update(_set_floor(repo, kind, 81, on_main), repo)


def test_floors_raised_on_main_later_do_not_fail_an_older_pull_request(tmp_path: Path) -> None:
    repo, ancestor = _coverage_repo(tmp_path, "backend")
    _git(repo, "checkout", "-q", "-b", "newer-main")
    baseline = _set_floor(repo, "backend", 90, ancestor)
    _git(repo, "commit", "-qam", "raise the floor")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "-")

    assert json.loads(baseline.read_text(encoding="utf-8"))["covered"] == 80
    check_update(baseline, repo)


@pytest.mark.parametrize("kind", ["backend", "frontend"])
def test_merged_coverage_is_not_compared_with_a_lowered_floor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    repo, ancestor = _coverage_repo(tmp_path, kind)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _set_floor(repo, kind, 40, ancestor)
    _git(repo, "commit", "-qam", "lower the floor")
    combining = importlib.import_module(f"combine_{kind}_coverage")
    monkeypatch.setattr(combining, "__file__", str(repo / "scripts/combine.py"))

    with pytest.raises(CoverageContractError, match="must not go down"):
        combining.combine(*[tmp_path] * (1 if kind == "backend" else 2))


@pytest.mark.parametrize("kind", ["backend", "frontend"])
def test_merged_coverage_reaches_its_floor_and_then_the_ratchet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    repo, _ = _coverage_repo(tmp_path, kind)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    output = tmp_path / "output"
    output.write_text("earlier=1\n")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    combining = importlib.import_module(f"combine_{kind}_coverage")
    monkeypatch.setattr(combining, "__file__", str(repo / "scripts/combine.py"))
    monkeypatch.setattr(combining, "verified_test_count", lambda *_: 1)
    summary = tmp_path / "summary.json"
    if kind == "backend":
        merge = lambda *paths: paths[-1].write_text(summary.read_text())  # noqa: E731
        monkeypatch.setattr(combining, "merge_coverage", merge)
    else:
        bun = tmp_path / "bun"
        folder = run_coverage_gate.FRONTEND_COVERAGE_DIRECTORY
        bun.write_text(f"#!/bin/sh\ncp '{summary}' \"${folder}/coverage-summary.json\"\n")
        bun.chmod(0o700)
        monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
        monkeypatch.setattr(combining, "require_every_shard", lambda *_: None)

    def combine(covered: int) -> dict[str, dict[str, int]]:
        count = {"covered": covered, "total": 1000}
        names = ("statements", "branches", "functions", "lines")
        totals = {"covered_lines": covered, "num_statements": 1000}
        _write(summary, {"totals": totals, "total": dict.fromkeys(names, count)})
        combining.combine(*[tmp_path] * (1 if kind == "backend" else 2))
        return {"line": count} if kind == "backend" else dict.fromkeys(names, count)

    with pytest.raises(CoverageContractError, match="fell more than"):
        combine(794)
    assert output.read_text() == "earlier=1\n"
    counts = combine(796)
    assert output.read_text() == f"earlier=1\ncoverage={json.dumps(counts)}\n"


@pytest.mark.parametrize("dirty", ["tracked", "untracked"])
def test_coverage_runner_rejects_dirty_repository(tmp_path: Path, dirty: str) -> None:
    repo, _ = _coverage_repo(tmp_path, "backend")
    target = repo / ("tracked.txt" if dirty == "tracked" else "untracked.txt")
    target.write_text("changed\n", encoding="utf-8")

    with pytest.raises(ProvenanceError, match="repository_changed"):
        run_coverage_gate.run_gate("backend", repo)


@pytest.mark.parametrize("mutation", ["head", "worktree"])
def test_coverage_runner_rejects_repository_change_during_measurement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mutation: str
) -> None:
    repo, _ = _coverage_repo(tmp_path, "backend")

    def measure(argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
        _write_measurement_report("backend", argv, env)
        if mutation == "head":
            _git(repo, "commit", "--allow-empty", "-qm", "measurement mutation")
        else:
            (repo / "measurement-residue.txt").write_text("residue\n", encoding="utf-8")

    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda _: "/fixture/uv")
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", measure)

    with pytest.raises(ProvenanceError, match="repository_changed"):
        run_coverage_gate.run_gate("backend", repo)


def test_coverage_runner_rejects_missing_fresh_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, _ = _coverage_repo(tmp_path, "backend")
    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda _: "/fixture/uv")
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", lambda *_args, **_kwargs: None)

    with pytest.raises(CoverageContractError, match="fresh report"):
        run_coverage_gate.run_gate("backend", repo)


def test_coverage_runner_prefers_validated_gate_uv_over_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given a reviewed absolute uv, when coverage runs, then PATH lookup is not used."""
    repo, _ = _coverage_repo(tmp_path, "backend")
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    uv.chmod(0o700)
    measured: list[list[str]] = []

    def measure(argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
        measured.append(argv)
        _write_measurement_report("backend", argv, env)

    monkeypatch.setenv("MOLDY_GATE_UV", str(uv))
    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda _command: None)
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", measure)

    run_coverage_gate.run_gate("backend", repo)

    assert measured[0][0] == str(uv)


def test_coverage_runner_nests_temporary_tree_in_isolated_run_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given a wrapper-owned root, coverage artifacts remain owned by wrapper cleanup."""
    repo, _ = _coverage_repo(tmp_path, "backend")
    run_root = tmp_path / ".moldy-test-run.a1B2c3D4"
    run_root.mkdir(mode=0o700)
    calls: list[tuple[list[str], Path, dict[str, str] | None, Path]] = []

    def measure(argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> None:
        assert env is not None
        assert Path(env["TMPDIR"]).stat().st_mode & 0o777 == 0o700
        report = _write_measurement_report("backend", argv, env)
        pytest_base_temp = report.parent / "pytest"
        assert f"--basetemp={pytest_base_temp}" in argv
        pytest_base_temp.mkdir(mode=0o700)
        (pytest_base_temp / "owned-by-main-session").write_text("active", encoding="utf-8")
        calls.append((argv, cwd, env, report))

    monkeypatch.setenv(run_coverage_gate.ISOLATED_RUN_ROOT_ENVIRONMENT_NAME, str(run_root))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.delenv(run_coverage_gate.GATE_UV_ENVIRONMENT_NAME, raising=False)
    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda _command: "/fixture/uv")
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", measure)

    run_coverage_gate.run_gate("backend", repo)

    _argv, _cwd, environment, report = calls[0]
    assert report.parent.parent == run_root
    assert environment is not None
    assert Path(environment["TMPDIR"]) == report.parent / "tmp"
    assert not report.parent.exists()


def test_coverage_runner_accepts_physical_wrapper_root_through_temp_alias(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given a symlinked system temp alias, the non-symlink wrapper leaf stays valid."""
    physical_temp = tmp_path / "physical-temp"
    physical_temp.mkdir(mode=0o700)
    logical_temp = tmp_path / "logical-temp"
    logical_temp.symlink_to(physical_temp, target_is_directory=True)
    physical_root = physical_temp / ".moldy-test-run.a1B2c3D4"
    physical_root.mkdir(mode=0o700)
    logical_root = logical_temp / physical_root.name

    monkeypatch.setenv(run_coverage_gate.ISOLATED_RUN_ROOT_ENVIRONMENT_NAME, str(logical_root))
    monkeypatch.setenv("TMPDIR", str(logical_temp))

    assert run_coverage_gate._coverage_temp_parent() == physical_root


def test_coverage_runner_accepts_nested_temp_inside_isolated_run_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given recursive coverage, its private temp tree retains the wrapper trust root."""
    run_root = tmp_path / ".moldy-test-run.a1B2c3D4"
    run_root.mkdir(mode=0o700)
    nested_temp = run_root / "moldy-backend-coverage-a1B2c3D4" / "tmp"
    nested_temp.mkdir(mode=0o700, parents=True)

    monkeypatch.setenv(run_coverage_gate.ISOLATED_RUN_ROOT_ENVIRONMENT_NAME, str(run_root))
    monkeypatch.setenv("TMPDIR", str(nested_temp))

    assert run_coverage_gate._coverage_temp_parent() == run_root


def test_coverage_runner_rejects_nested_temp_inside_another_isolated_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given unrelated recursive temp state, coverage does not widen its trust boundary."""
    run_root = tmp_path / ".moldy-test-run.a1B2c3D4"
    run_root.mkdir(mode=0o700)
    other_temp = tmp_path / ".moldy-test-run.e5F6g7H8" / "nested" / "tmp"
    other_temp.mkdir(mode=0o700, parents=True)

    monkeypatch.setenv(run_coverage_gate.ISOLATED_RUN_ROOT_ENVIRONMENT_NAME, str(run_root))
    monkeypatch.setenv("TMPDIR", str(other_temp))

    with pytest.raises(CoverageContractError, match="isolated coverage root"):
        run_coverage_gate._coverage_temp_parent()


@pytest.mark.parametrize("mutation", ["missing", "wrong_prefix", "symlink", "permissions"])
def test_coverage_runner_rejects_untrusted_isolated_run_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mutation: str
) -> None:
    """Given an untrusted wrapper root, coverage fails before creating artifacts."""
    candidate = tmp_path / ".moldy-test-run.a1B2c3D4"
    if mutation == "wrong_prefix":
        candidate = tmp_path / "not-a-wrapper-root"
        candidate.mkdir(mode=0o700)
    elif mutation == "symlink":
        target = tmp_path / "target"
        target.mkdir(mode=0o700)
        candidate.symlink_to(target, target_is_directory=True)
    elif mutation == "permissions":
        candidate.mkdir(mode=0o700)
        candidate.chmod(0o770)

    monkeypatch.setenv(run_coverage_gate.ISOLATED_RUN_ROOT_ENVIRONMENT_NAME, str(candidate))

    with pytest.raises(CoverageContractError, match="isolated coverage root"):
        run_coverage_gate._coverage_temp_parent()


@pytest.mark.parametrize("override", ["relative", "missing", "non_executable"])
def test_coverage_runner_rejects_invalid_gate_uv_without_path_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, override: str
) -> None:
    """Given a hostile override, when coverage runs, then it fails instead of PATH lookup."""
    repo, _ = _coverage_repo(tmp_path, "backend")
    non_executable = tmp_path / "not-executable-uv"
    non_executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    non_executable.chmod(0o600)
    configured = {
        "relative": "uv",
        "missing": str(tmp_path / "missing-uv"),
        "non_executable": str(non_executable),
    }[override]
    monkeypatch.setenv(run_coverage_gate.GATE_UV_ENVIRONMENT_NAME, configured)
    monkeypatch.setattr(run_coverage_gate.shutil, "which", lambda _command: "/fixture/uv")

    with pytest.raises(RuntimeError, match="MOLDY_GATE_UV"):
        run_coverage_gate.run_gate("backend", repo)
