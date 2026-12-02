"""Database scope for HTTP tests that use independent post-commit workers."""

import pytest

from tests.conftest import TestSession
from tests.sqlite_test_engine import concurrent_sqlite_sessions

__all__ = ["concurrent_sqlite_sessions"]


@pytest.fixture
def room_share_sessions(monkeypatch: pytest.MonkeyPatch, concurrent_sqlite_sessions: None) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
