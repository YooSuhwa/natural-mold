"""Fail-closed coverage baseline verification for backend and frontend reports."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

SCHEMA_VERSION: Final = 2
MOST_ALLOWED_DROP: Final = 0.5
SHA40: Final = re.compile(r"[0-9a-f]{40}\Z")
FRONTEND_MEASUREMENT_COMMANDS: Final = (
    "pnpm exec vitest --coverage --run",
    "bun run vitest --coverage --run",
)
BACKEND_KEYS: Final = {
    "schema_version",
    "source_commit",
    "measurement_command",
    "allowed_drop_points",
    "metric",
    "covered",
    "total",
    "minimum_percent",
}
FRONTEND_KEYS: Final = {
    "schema_version",
    "source_commit",
    "measurement_command",
    "allowed_drop_points",
    "metrics",
}


class CoverageContractError(RuntimeError):
    """A coverage report or baseline violates the reviewed contract."""


@dataclass(frozen=True, slots=True)
class Metric:
    covered: int
    total: int
    minimum_percent: float

    @property
    def percent(self) -> float:
        return self.covered * 100 / self.total


def _load(path: Path) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CoverageContractError(f"cannot read coverage JSON: {path}") from error
    if not isinstance(raw, dict):
        raise CoverageContractError("coverage JSON must be an object")
    return raw


def _integer(raw: object, field: str) -> int:
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        raise CoverageContractError(f"{field} must be a non-negative integer")
    return raw


def _number(raw: object, field: str) -> float:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        raise CoverageContractError(f"{field} must be numeric")
    value = float(raw)
    if not math.isfinite(value):
        raise CoverageContractError(f"{field} must be finite")
    return value


def _baseline_metric(raw: object, name: str) -> Metric:
    if not isinstance(raw, dict) or set(raw) != {"covered", "total", "minimum_percent"}:
        raise CoverageContractError(f"baseline metric {name} has an invalid schema")
    metric = Metric(
        covered=_integer(raw["covered"], f"{name}.covered"),
        total=_integer(raw["total"], f"{name}.total"),
        minimum_percent=_number(raw["minimum_percent"], f"{name}.minimum_percent"),
    )
    if (
        metric.total == 0
        or metric.covered > metric.total
        or not 0 <= metric.minimum_percent <= 100
        or metric.percent != metric.minimum_percent
    ):
        raise CoverageContractError(f"baseline metric {name} is arbitrary or inconsistent")
    return metric


def _allowed_drop(baseline: dict[str, object]) -> float:
    return _number(baseline.get("allowed_drop_points"), "allowed_drop_points")


def _floors(baseline: dict[str, object]) -> dict[str, Metric]:
    if "metrics" not in baseline:
        floor = {key: baseline.get(key) for key in ("covered", "total", "minimum_percent")}
        return {"line": _baseline_metric(floor, "line")}
    metrics = baseline["metrics"]
    if not isinstance(metrics, dict):
        raise CoverageContractError("frontend coverage metrics are missing")
    return {
        name: _baseline_metric(metrics.get(name), name)
        for name in ("statements", "branches", "functions", "lines")
    }


def _assert_common(
    baseline: dict[str, object], *, keys: set[str], measurement_commands: tuple[str, ...]
) -> None:
    if set(baseline) != keys:
        raise CoverageContractError("coverage baseline keys are invalid")
    if baseline.get("schema_version") != SCHEMA_VERSION:
        raise CoverageContractError("unsupported coverage baseline schema")
    if _allowed_drop(baseline) > MOST_ALLOWED_DROP:
        raise CoverageContractError(
            f"coverage may fall at most {MOST_ALLOWED_DROP} points below its floor"
        )
    source_commit = baseline.get("source_commit")
    if not isinstance(source_commit, str) or SHA40.fullmatch(source_commit) is None:
        raise CoverageContractError("coverage baseline source commit is invalid")
    if baseline.get("measurement_command") not in measurement_commands:
        raise CoverageContractError("coverage baseline command is invalid")


def baseline_source_commit(path: Path, kind: str) -> str:
    """Return a source commit only after the tracked baseline envelope validates."""
    baseline = _load(path)
    if kind == "backend":
        _assert_common(
            baseline,
            keys=BACKEND_KEYS,
            measurement_commands=("uv run pytest --cov=app --cov-report=json",),
        )
    elif kind == "frontend":
        _assert_common(
            baseline,
            keys=FRONTEND_KEYS,
            measurement_commands=FRONTEND_MEASUREMENT_COMMANDS,
        )
    else:
        raise CoverageContractError("unsupported coverage baseline kind")
    source_commit = baseline["source_commit"]
    if not isinstance(source_commit, str):
        raise CoverageContractError("coverage baseline source commit is invalid")
    return source_commit


def check_backend(baseline_path: Path, report_path: Path) -> dict[str, Metric]:
    baseline = _load(baseline_path)
    _assert_common(
        baseline,
        keys=BACKEND_KEYS,
        measurement_commands=("uv run pytest --cov=app --cov-report=json",),
    )
    if baseline.get("metric") != "line":
        raise CoverageContractError("backend coverage metric must be line")
    expected = _floors(baseline)["line"]
    report = _load(report_path)
    totals = report.get("totals")
    if not isinstance(totals, dict):
        raise CoverageContractError("backend report totals are missing")
    actual = Metric(
        covered=_integer(totals.get("covered_lines"), "covered_lines"),
        total=_integer(totals.get("num_statements"), "num_statements"),
        minimum_percent=expected.minimum_percent,
    )
    _assert_no_regression("line", expected, actual, _allowed_drop(baseline))
    return {"line": actual}


def check_frontend(baseline_path: Path, summary_path: Path) -> dict[str, Metric]:
    baseline = _load(baseline_path)
    _assert_common(
        baseline,
        keys=FRONTEND_KEYS,
        measurement_commands=FRONTEND_MEASUREMENT_COMMANDS,
    )
    summary = _load(summary_path).get("total")
    if not isinstance(summary, dict):
        raise CoverageContractError("frontend coverage metrics are missing")
    result: dict[str, Metric] = {}
    for name, expected in _floors(baseline).items():
        actual_raw = summary.get(name)
        if not isinstance(actual_raw, dict):
            raise CoverageContractError(f"frontend report metric {name} is missing")
        actual = Metric(
            covered=_integer(actual_raw.get("covered"), f"{name}.covered"),
            total=_integer(actual_raw.get("total"), f"{name}.total"),
            minimum_percent=expected.minimum_percent,
        )
        _assert_no_regression(name, expected, actual, _allowed_drop(baseline))
        result[name] = actual
    return result


def _assert_no_regression(name: str, expected: Metric, actual: Metric, allowed_drop: float) -> None:
    if (
        actual.total == 0
        or actual.covered > actual.total
        or actual.percent < expected.percent - allowed_drop
    ):
        raise CoverageContractError(
            f"{name} coverage fell more than {allowed_drop} points below its floor "
            f"(actual={actual.covered}/{actual.total}, "
            f"floor={expected.covered}/{expected.total})"
        )


def check_update(baseline_path: Path, repo: Path) -> None:
    """Refuse a floor that is lower than on main or was not measured on main."""

    def git(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *arguments], cwd=repo, stdout=subprocess.PIPE, text=True, check=False
        )

    base = git("merge-base", "HEAD", "origin/main").stdout.strip()
    on_main = git("show", f"{base}:{baseline_path.relative_to(repo).as_posix()}")
    if not base or on_main.returncode:
        raise CoverageContractError("cannot read the coverage floors of origin/main: fetch it")
    baseline = _load(baseline_path)
    source = str(baseline.get("source_commit"))
    if git("merge-base", "--is-ancestor", source, base).returncode:
        raise CoverageContractError(f"the coverage of {source} is no floor: it is not on main")
    floors = _floors(baseline)
    for name, before in _floors(json.loads(on_main.stdout)).items():
        if floors[name].percent < before.percent:
            raise CoverageContractError(
                f"the {name} coverage floor must not go down from {before.percent:.2f}% "
                f"to {floors[name].percent:.2f}%: put it back and add tests"
            )


def hand_over(metrics: dict[str, Metric]) -> None:
    """Give the measured counts to the coverage-ratchet job of the same CI run."""
    if output := os.environ.get("GITHUB_OUTPUT"):
        counts = {
            name: {"covered": metric.covered, "total": metric.total}
            for name, metric in metrics.items()
        }
        with Path(output).open("a", encoding="utf-8") as stream:
            stream.write(f"coverage={json.dumps(counts)}\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=("backend", "frontend"))
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    match args.kind:
        case "backend":
            metrics = check_backend(args.baseline, args.report)
        case "frontend":
            metrics = check_frontend(args.baseline, args.report)
    print(
        json.dumps(
            {
                name: {
                    "covered": metric.covered,
                    "total": metric.total,
                    "percent": metric.percent,
                }
                for name, metric in metrics.items()
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
