import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from tests.authz import prepared_adapter_testkit as adapter
from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.test_team_split import mixed_peers


@pytest.mark.integration
async def test_mixed_roles_with_rls(engines, monkeypatch, tmp_path):
    admin, app = engines
    sessions = async_sessionmaker(app, expire_on_commit=False)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    seed = adapter.seed_graph

    async def seed_enrolled(*args, **kwargs):
        graph = await seed(*args, **kwargs)
        ctx = graph.context
        monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
        return graph

    monkeypatch.setattr(adapter, "seed_graph", seed_enrolled)
    for name in (
        "app.chat_recovery.fence",
        "app.services.agent_execution_runtime",
        "app.async_tasks.slots",
    ):
        monkeypatch.setattr(name + ".async_session", sessions)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        await mixed_peers(db, tmp_path, monkeypatch)
