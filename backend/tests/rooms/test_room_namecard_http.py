import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.fake import FakeAuthz
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.models.organization import Tenant
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    DetectionAction,
)
from tests.authz.d04_support import allow
from tests.rooms.direct_work_fixture import make_direct_work


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_roster_http_publishes_descriptions_under_the_viewers_current_policy(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    action: DetectionAction,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db, agent_count=2)
    public, protected = work.agents
    public.description = "A\n" + "B" * 180
    protected.description = "member123@example.com"
    tenant = await db.get_one(Tenant, work.actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", prohibit_original=True, on_detection=action
        ).model_dump(mode="json"),
    }
    await db.commit()

    url = f"/api/rooms/{work.room.id}/authors"
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    response = await client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    roster = {entry["id"]: entry for entry in response.json()["participants"]}
    assert roster[str(public.id)]["description"] == "A " + "B" * 158
    if action == "redact":
        assert roster[str(protected.id)]["description"] == "[이메일]"
    else:
        assert "description" not in roster[str(protected.id)]
    assert "description" not in roster[str(work.actor.user_id)]
    assert "member123@example.com" not in response.text

    viewer = AuthzService(FakeAuthz(allow(("can_view", f"room:{work.room.id}"))), mode="enforce")
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: viewer)
    response = await client.get(url)
    assert response.status_code == 200
    visible = {entry["id"]: entry for entry in response.json()["participants"]}
    assert visible.keys() == roster.keys()
    assert all("description" not in entry for entry in visible.values())


async def test_oversized_existing_agent_description_does_not_close_the_room_roster(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db)
    agent = work.agents[0]
    agent.description = "가" * (MAX_QUEUE_INPUT_BYTES // 3 + 1)
    tenant = await db.get_one(Tenant, work.actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(mode="json"),
    }
    await db.commit()
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)

    response = await client.get(f"/api/rooms/{work.room.id}/authors")
    assert response.status_code == 200, response.text[:200]
    entry = next(item for item in response.json()["participants"] if item["id"] == str(agent.id))
    assert entry["displayName"] == agent.name
    assert "description" not in entry
