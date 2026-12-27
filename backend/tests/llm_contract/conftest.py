"""Keep every test of this folder off the network, and warn when the recordings get old."""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Any

import pytest

from tests.llm_contract.recordings import RECORDED, SKILL_RECORDED
from tests.quarantine import today

LONGEST = timedelta(days=60)
RECORD_AGAIN = "cd backend && uv run python -m scripts.record_llm_contract"


@contextmanager
def no_network() -> Iterator[None]:
    """Refuse every connection and fail at the end, even when the caller hid the refusal."""
    tried: list[str] = []

    def refuse(*_: Any, **__: Any) -> None:
        tried.append("녹화본을 재생하는 동안 네트워크를 쓰려고 했습니다.")
        raise OSError(tried[-1])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", refuse)
        patch.setattr(socket.socket, "connect_ex", refuse)
        patch.setattr(socket, "getaddrinfo", refuse)
        yield
    assert not tried, tried[0]


@pytest.fixture(autouse=True)
def _no_network() -> Iterator[None]:
    with no_network():
        yield


def old_recordings(on: date, trials: dict[str, dict[str, Any]] | None = None) -> list[str]:
    return [
        name
        for name, recording in (RECORDED if trials is None else trials).items()
        if date.fromisoformat(recording["recorded_on"]) + LONGEST < on
    ]


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """Of the CI jobs only one turns the warning into an annotation."""
    on = today()
    prefix = "::warning::" if os.environ.get("GITHUB_JOB") == "guards" else ""
    if old := old_recordings(on):
        terminalreporter.write_line(
            f"{prefix}모델 응답 녹화본 {len(old)}건이 {LONGEST.days}일을 넘었습니다"
            f"({', '.join(old)}). 다시 녹화하세요: {RECORD_AGAIN}"
        )
    if trials := old_recordings(on, SKILL_RECORDED):
        terminalreporter.write_line(
            f"{prefix}스킬 평가 녹화본 {len(trials)}건이 {LONGEST.days}일을 넘었습니다"
            f"({', '.join(trials)}). 비용과 동의를 확인한 뒤 docs/e2e-coverage.md의 "
            "스킬 평가 절차에 따라 가상 과제를 다시 녹화하세요."
        )
