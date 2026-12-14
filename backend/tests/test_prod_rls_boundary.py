from unittest.mock import AsyncMock, MagicMock

import pytest

from app.jobs.worker import serve
from app.security.production_check import enforce_production_safety
from tests.test_production_check import _make


@pytest.mark.parametrize(
    "overrides",
    [
        {"db_rls_enabled": False},
        {"db_rls_enabled": True, "database_url": "sqlite+aiosqlite://"},
        {
            "db_rls_enabled": True,
            "database_url_sync": "postgresql://other@db.internal/moldy?sslmode=verify-full",
        },
    ],
)
def test_multi_requires_rls(overrides):
    with pytest.raises(RuntimeError, match="RLS"):
        enforce_production_safety(_make(deployment_mode="multi_tenant", **overrides))


@pytest.mark.parametrize("kinds", [(), ("agent_run",)])
async def test_workers_reject_before_setup(monkeypatch, kinds):
    worker = MagicMock(types=kinds, run_forever=AsyncMock())
    before = AsyncMock(side_effect=RuntimeError("role failure"))
    init = AsyncMock(side_effect=AssertionError("worker started too early"))
    monkeypatch.setattr("app.security.rls_role_check.enforce_rls_role_safety", before)
    monkeypatch.setattr("app.agent_runtime.checkpointer.init_checkpointer", init)
    with pytest.raises(RuntimeError, match="role failure"):
        await serve(worker)
    init.assert_not_awaited()
    worker.run_forever.assert_not_awaited()
