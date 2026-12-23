"""A quarantined test shows its failure without failing the run, until its day has passed."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from tests import quarantine

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND.parent / "scripts"))

from ci_timings import unit_rows  # noqa: E402
from postgres_cleanup_checker import (  # noqa: E402
    ManifestValidationError,
    _validate_test_receipt,
)
from postgres_test_runner import _show_quarantined  # noqa: E402

MOST_TESTS = 10
TODAY = date(2026, 1, 31)
FILE = "test_trial.py"
REASON = "두 요청의 순서가 바뀐다"
LINK = "https://github.com/example/repository/issues/1"
TROUBLED = {
    "test_call": "def test_call():\n    assert False, 'now and then'\n",
    "test_number": "@pytest.mark.parametrize('number', [1, 2])\n"
    "def test_number(number):\n    assert number == 1\n",
    "test_setup": "@pytest.fixture\ndef broken():\n    raise OSError('no setup')\n"
    "def test_setup(broken):\n    pass\n",
    "test_teardown": "@pytest.fixture\ndef leaking():\n    yield\n    raise OSError('no end')\n"
    "def test_teardown(leaking):\n    pass\n",
    "test_hangs": "@pytest.mark.timeout(1)\ndef test_hangs():\n    time.sleep(60)\n",
}


def _entry(test: str, days: int = 14, **changes: object) -> dict[str, Any]:
    expires = TODAY + timedelta(days=days)
    return {"test": test, "reason": REASON, "link": LINK, "expires": expires, **changes}


def _problems(entries: list[dict[str, Any]]) -> list[str]:
    """Return what is wrong with the list, apart from tests that do not exist."""
    flaws = [(entry.get("test"), quarantine.flaw(entry)) for entry in entries]
    problems = [f"{test}: {flaw}" for test, flaw in flaws if flaw]
    if len(entries) > MOST_TESTS:
        problems.append(f"{MOST_TESTS}개까지만 격리할 수 있습니다. 먼저 있던 테스트를 고치세요")
    return problems


def _pytest(*arguments: str, **environment: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", *arguments],
        cwd=BACKEND,
        env={**os.environ, "GITHUB_JOB": "", "GITHUB_STEP_SUMMARY": "", **environment},
        capture_output=True,
        text=True,
    )


def _unknown(entries: list[dict[str, Any]]) -> list[str]:
    """Return the entries that would change nothing, because no test has that name."""
    files = {entry["test"].partition("::")[0] for entry in entries}
    existing = [file for file in files if (BACKEND / file).is_file()]
    tests = _pytest("--collect-only", "-q", "-m", "", *existing).stdout.splitlines()
    tests += [test.partition("[")[0] for test in tests]
    return [entry["test"] for entry in entries if entry["test"] not in tests]


def test_the_list_is_complete_and_names_tests_that_exist() -> None:
    entries = quarantine.entries()
    problems = _problems(entries)
    if entries and not problems:
        problems = [
            f"{test}: 이런 테스트가 없습니다. CI 로그에서 FAILED 뒤에 나오는 이름을 적으세요"
            for test in _unknown(entries)
        ]
    assert not problems, "\n".join(["tests/quarantine.toml을 고치세요.", *problems])


def test_an_entry_has_to_name_a_test() -> None:
    file = "tests/test_quarantine.py"
    test = f"{file}::test_an_entry_with_a_flaw_is_refused"
    unknown = [file, f"{test}_twice", "tests/test_deleted.py::test_deleted"]
    entries = [_entry(name) for name in (test, f"{test}[entries3-None]", *unknown)]
    assert _unknown(entries) == unknown


@pytest.mark.parametrize(
    ("entries", "problem"),
    [
        ([_entry("a")] * 10, None),
        ([_entry("a")] * 11, "10개까지만"),
        ([_entry("a", days=15)], "까지만 적을 수"),
        ([_entry("a", days=-30)], None),
        ([_entry("a", reason="")], "reason을 적으세요"),
        ([_entry("a", link="나중에")], "PR 주소를"),
        ([_entry("a", expires="2026-01-31")], "따옴표 없이"),
    ],
)
def test_an_entry_with_a_flaw_is_refused(
    entries: list[dict[str, Any]], problem: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quarantine, "today", lambda: TODAY)
    problems = _problems(entries)
    assert problems == [] if problem is None else problem in problems[0]


def test_a_day_ends_at_midnight_in_korea(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Mock(now=lambda zone: datetime(2026, 1, 31, 15, tzinfo=UTC).astimezone(zone))
    monkeypatch.setattr(quarantine, "datetime", clock)
    assert quarantine.today() == date(2026, 2, 1)


def _write(folder: Path, bodies: dict[str, str], **days_left: int) -> None:
    (folder / FILE).write_text("import time\nimport pytest\n" + "".join(bodies.values()))
    (folder / "conftest.py").write_text(
        "import datetime\n"
        "from pathlib import Path\n"
        "from tests import quarantine\n"
        f"quarantine.today = lambda: {TODAY!r}\n"
        "quarantine.LIST = Path(__file__).with_name('quarantine.toml')\n"
    )
    (folder / "quarantine.toml").write_text(
        "".join(
            f'[[tests]]\ntest = "{FILE}::{name}"\nreason = "{REASON}"\nlink = "{LINK}"\n'
            f"expires = {TODAY + timedelta(days=days_left.get(name, 0))}\n"
            for name in bodies
        )
    )


def _run_shard(folder: Path, **environment: str) -> subprocess.CompletedProcess[str]:
    shard = hashlib.sha256(FILE.encode()).digest()[-1] % 4 + 1
    return _pytest(
        *("-n", "2", "-p", "tests.quarantine", "-p", "tests.unit_shard_plugin"),
        *(f"--unit-shard={shard}", f"--unit-receipt={folder / 'receipt.json'}"),
        *("--rootdir", str(folder), "-c", os.devnull, str(folder)),
        **{"MOLDY_UNIT_TIMINGS": str(folder / "timings.json"), **environment},
    )


def test_a_unit_run_shows_quarantined_tests_and_passes(tmp_path: Path) -> None:
    _write(tmp_path, TROUBLED, test_call=3, test_number=4)

    run = _run_shard(tmp_path)

    assert run.returncode == 0, run.stdout
    for days, outcome in (
        (3, f"FAILED {FILE}::test_call - AssertionError: now and then"),
        (4, f"PASSED {FILE}::test_number[1]"),
        (4, f"FAILED {FILE}::test_number[2] - assert 2 == 1"),
        (0, f"FAILED {FILE}::test_setup - OSError: no setup"),
        (0, f"FAILED {FILE}::test_teardown - OSError: no end"),
        (0, f"FAILED {FILE}::test_hangs - Failed: Timeout (>1.0s) from pytest-timeout."),
    ):
        reason = f"{REASON} ({LINK}, {TODAY + timedelta(days=days)}까지 격리)"
        assert f"격리한 테스트: {outcome}\n  {reason}\n" in run.stdout
    assert f"\n{FILE}::test_setup의 격리가 {TODAY}에 끝납니다." in run.stdout
    assert f"\n{FILE}::test_call의 격리가 " in run.stdout
    assert f"\n{FILE}::test_number의 격리가 " not in run.stdout
    assert len(json.loads((tmp_path / "receipt.json").read_text())["executed"]) == 6
    assert len(unit_rows(json.loads((tmp_path / "timings.json").read_text()), True)) == 6


def test_a_test_blocks_again_after_its_last_day(tmp_path: Path) -> None:
    _write(tmp_path, {"test_call": TROUBLED["test_call"]}, test_call=-1)

    run = _run_shard(tmp_path, GITHUB_JOB="guards")

    assert run.returncode == 1
    assert f"\nFAILED {FILE}::test_call - AssertionError: now and then\n" in run.stdout
    yesterday = TODAY - timedelta(days=1)
    warning = f"\n::warning::{FILE}::test_call의 격리가 {yesterday}에 끝났습니다."
    assert run.stdout.count(warning) == 1


def _run_postgres(folder: Path) -> dict[str, Any]:
    receipt = folder / "receipt.json"
    _pytest(
        *("-p", "tests.quarantine", "-p", "tests.postgres_execution_plugin"),
        *("--rootdir", str(folder), "-c", os.devnull, str(folder)),
        MOLDY_PG_TEST_RECEIPT=str(receipt),
    )
    return json.loads(receipt.read_text())


def test_a_postgres_run_shows_quarantined_tests_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, TROUBLED)

    _validate_test_receipt(_run_postgres(tmp_path))
    _show_quarantined(tmp_path / "quarantined.json", "")

    shown = capsys.readouterr().out
    assert f"격리한 테스트: FAILED {FILE}::test_setup - OSError: no setup\n  {REASON}" in shown
    assert f"격리한 테스트: PASSED {FILE}::test_number[1]\n  {REASON}" in shown


def test_a_postgres_run_still_refuses_failures_and_skips(tmp_path: Path) -> None:
    skips = "def test_skips():\n    pytest.skip('for real')\n"
    _write(tmp_path, {"test_call": TROUBLED["test_call"], "test_skips": skips}, test_call=-1)

    receipt = _run_postgres(tmp_path)

    assert receipt["failed_node_ids"] == [f"{FILE}::test_call"]
    assert receipt["skipped_node_ids"] == [f"{FILE}::test_skips"]
    with pytest.raises(ManifestValidationError, match="failed_nodes"):
        _validate_test_receipt(receipt)
    with pytest.raises(ManifestValidationError, match="skipped_nodes"):
        _validate_test_receipt({**receipt, "failed_node_ids": []})
