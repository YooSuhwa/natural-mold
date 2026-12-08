"""Database engine ownership shutdown contract."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app import database


@pytest.mark.asyncio
async def test_shutdown_database_disposes_application_engine(monkeypatch) -> None:
    dispose = AsyncMock()
    engine = type("FakeEngine", (), {"dispose": dispose})()
    monkeypatch.setattr(database, "engine", engine)

    await database.shutdown_database()

    dispose.assert_awaited_once_with()
