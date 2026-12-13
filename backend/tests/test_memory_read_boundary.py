import pytest
from sqlalchemy import func, select

from app.models.memory import AgentMemorySettings, UserMemorySettings
from tests.conftest import TestSession, seed_agent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ["/api/me/memory-settings", "/api/me/memory-policy", "/api/agents/{agent_id}/memory-settings"],
)
async def test_first_reads_do_not_persist(db, client, path, monkeypatch):
    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)
    _, _, agent = await seed_agent(db)
    await db.commit()
    url = path.format(agent_id=agent.id)
    first = await client.get(url)
    second = await client.get(url)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    async with TestSession() as fresh:
        for model in (UserMemorySettings, AgentMemorySettings):
            assert await fresh.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize(
    ("route", "key", "value", "table"),
    [
        ("/api/me/memory-settings", "memory_write_policy", "auto", UserMemorySettings),
        (
            "/api/agents/{agent_id}/memory-settings",
            "memory_policy_override",
            "off",
            AgentMemorySettings,
        ),
    ],
)
async def test_patch_creates_once_and_get_preserves_timestamp(db, client, route, key, value, table):
    import asyncio

    _, _, agent = await seed_agent(db)
    await db.commit()
    path = route.format(agent_id=agent.id)
    first, second = await asyncio.gather(client.get(path), client.get(path))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    async with TestSession() as fresh:
        assert await fresh.scalar(select(func.count()).select_from(table)) == 0
    saved = await client.patch(path, json={key: value})
    assert saved.status_code == 200
    assert saved.json()[key] == value
    async with TestSession() as fresh:
        stamp = (await fresh.scalars(select(table.updated_at))).one()
    assert (await client.get(path)).json()[key] == value
    async with TestSession() as fresh:
        assert (await fresh.scalars(select(table.updated_at))).one() == stamp
