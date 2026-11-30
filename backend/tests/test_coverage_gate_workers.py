"""The backend coverage gate measures the parallel CI suite in its one run."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import run_coverage_gate  # noqa: E402
from check_coverage_baseline import CoverageContractError  # noqa: E402

from tests.test_coverage_governance import (  # noqa: E402
    _coverage_repo,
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
    assert argv[:6] == ["/fixture/uv", "run", "pytest", "-n", "4", "--cov=app"]
    assert env is not None and Path(env["COVERAGE_FILE"]).parent == Path(env["TMPDIR"]).parent


@pytest.mark.parametrize(("kind", "workers"), [("frontend", 4), ("backend", 0)])
def test_coverage_runner_rejects_invalid_worker_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, workers: int
) -> None:
    repo, _ = _coverage_repo(tmp_path, kind)
    monkeypatch.setattr(run_coverage_gate, "_run_measurement", pytest.fail)

    with pytest.raises(CoverageContractError, match="workers"):
        run_coverage_gate.run_gate(kind, repo, workers=workers)


@pytest.mark.parametrize("problem", ["none", "missing", "duplicate", "wrong_head", "wrong_suite"])
def test_combined_unit_receipt_requires_the_full_collection_once(
    tmp_path: Path, problem: str
) -> None:
    import hashlib
    import json

    from combine_backend_coverage import verified_test_count

    digest = hashlib.sha256(b"a\nb").hexdigest()
    shards = [tmp_path / "one", tmp_path / "two"]
    for path, nodes in zip(shards, [["a"], ["b"]], strict=True):
        path.mkdir()
        receipt = {"collection_sha256": digest, "commit": "head", "executed": nodes}
        if path == shards[1]:
            if problem == "missing":
                receipt["executed"] = []
            elif problem == "duplicate":
                receipt["executed"] = ["a", "b"]
            elif problem == "wrong_head":
                receipt["commit"] = "old"
            elif problem == "wrong_suite":
                receipt["collection_sha256"] = "different"
        (path / "receipt.json").write_text(json.dumps(receipt))
    if problem == "none":
        assert verified_test_count(shards, "head") == 2
    else:
        with pytest.raises(CoverageContractError, match="unit shards"):
            verified_test_count(shards, "head")


def test_backend_shards_combine_distinct_lines_and_require_both_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from combine_backend_coverage import merge_coverage
    from coverage import CoverageData

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "app"
    source.mkdir()
    (source / "example.py").write_text("a = 1\nb = 2\nc = 3\n")
    config = Path(__file__).resolve().parents[1] / "quality/shard.coveragerc"
    report = tmp_path / "result.json"
    shards = [tmp_path / "one", tmp_path / "two"]
    for shard, lines in zip(shards, [{1, 2}, {2, 3}], strict=True):
        shard.mkdir()
        data = CoverageData(basename=str(shard / "coverage.db"))
        data.add_lines({"app/example.py": lines})
        data.write()
    merge_coverage(shards, config, report)
    totals = json.loads(report.read_text())["totals"]
    assert (totals["covered_lines"], totals["num_statements"]) == (3, 3)
    (shards[1] / "coverage.db").unlink()
    with pytest.raises(CoverageContractError, match="empty or missing coverage"):
        merge_coverage(shards, config, report)
