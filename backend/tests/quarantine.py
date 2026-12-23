"""Let a test that fails now and then run on without failing the run, for two weeks at most.

The tests in ``quarantine.toml`` run as ever, but a failure only shows up in the log. An entry
with a flaw or past its day changes nothing: the test blocks again.

PYTEST_DONT_REWRITE: other plugins import this module before pytest could rewrite it.
"""

from __future__ import annotations

import os
import re
import sys
import tomllib
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from ci_failure_output import describe_failure  # noqa: E402

LIST = Path(__file__).with_name("quarantine.toml")
LONGEST = timedelta(days=14)
WARNING = timedelta(days=3)
LINK = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+")


def entries() -> list[dict[str, Any]]:
    return tomllib.loads(LIST.read_text(encoding="utf-8")).get("tests", [])


def today() -> date:
    return datetime.now(ZoneInfo("Asia/Seoul")).date()


def flaw(entry: dict[str, Any]) -> str | None:
    """Say what is wrong with an entry, or None when it counts."""
    test, reason, link, expires = map(entry.get, ("test", "reason", "link", "expires"))
    if not test or not reason:
        return "test와 reason을 적으세요"
    if not LINK.fullmatch(str(link)):
        return "link에 GitHub 이슈나 PR 주소를 적으세요"
    if type(expires) is not date:
        return "expires에 끝나는 날을 2026-01-31처럼 따옴표 없이 적으세요"
    if expires > today() + LONGEST:
        return f"expires는 {today() + LONGEST}까지만 적을 수 있습니다"
    return None


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    valid = {
        entry["test"]: f"{entry['reason']} ({entry['link']}, {entry['expires']}까지 격리)"
        for entry in entries()
        if flaw(entry) is None and today() <= entry["expires"]
    }
    for item in items:
        reason = valid.get(item.nodeid) or valid.get(item.nodeid.partition("[")[0])
        if reason:
            item.add_marker(pytest.mark.xfail(reason=reason, strict=False))
            item.user_properties.append(("quarantine", reason))


def outcome(report: pytest.TestReport) -> str | None:
    """Describe how a quarantined test ended, or return None for any other report."""
    reason = dict(report.user_properties).get("quarantine")
    if not reason or not hasattr(report, "wasxfail"):
        return None
    result = f"PASSED {report.nodeid}"
    if report.skipped:
        result = describe_failure(report.nodeid, report.longrepr)
    return f"격리한 테스트: {result}\n  {reason}"


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """Warn before a test blocks again. Of the CI jobs only one turns it into an annotation."""
    prefix = "::warning::" if os.environ.get("GITHUB_JOB") == "guards" else ""
    for entry in entries():
        if flaw(entry) is None and entry["expires"] <= today() + WARNING:
            verb = "끝났습니다" if entry["expires"] < today() else "끝납니다"
            terminalreporter.write_line(
                f"{prefix}{entry['test']}의 격리가 {entry['expires']}에 {verb}. "
                "테스트를 고치고 tests/quarantine.toml에서 지우세요."
            )
