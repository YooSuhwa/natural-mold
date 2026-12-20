from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service
from app.feature_settings import CHAT_PAST_CONVERSATIONS, MOLDY_MAIN, PROJECTS_ROOMS, with_feature
from app.models import Agent, Conversation, ConversationRun
from app.models.moldy import MoldyProfile
from app.models.organization import Organization, Tenant
from app.services import rooms
from tests.authz.unit_scope_fixture import TEST_ORG_ID
from tests.conftest import TEST_USER_ID
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_sessions import request

URL = "/api/moldy/home/starters"


async def test_suggest_only_available_actions_without_reading_titles_or_creating_sessions(
    client: AsyncClient, db: AsyncSession, configured: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = await db.get_one(Organization, TEST_ORG_ID)
    tenant = await db.get_one(Tenant, org.tenant_id)
    for row in (org, tenant):
        row.settings = with_feature(row.settings, CHAT_PAST_CONVERSATIONS, True)
        row.settings = with_feature(row.settings, PROJECTS_ROOMS, True)
    await db.commit()
    initial = await client.get(URL)
    assert initial.status_code == 200, initial.text
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json() == {"recent": False, "projects": False, "pending": False}
    scope = {"user_id": TEST_USER_ID, "tenant_id": tenant.id, "org_id": org.id}
    agent = Agent(**scope, name="일정 비서", model_id=configured, system_prompt="private")
    db.add(agent)
    await db.flush()
    conv = Conversation(
        **scope,
        source="ui",
        agent_id=agent.id,
        agent_name_snapshot=agent.name,
        title="개인 계획",
        last_activity_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db.add(conv)
    await db.commit()
    assert not (await client.get(URL)).json()["recent"]
    for actor, expected in (("agent", False), (None, True)):
        db.add(
            ConversationRun(
                **scope,
                agent_id=agent.id,
                conversation_id=conv.id,
                source="chat",
                status="completed",
                run_source="CHAT",
                invoker_type=actor,
                input_preview="private",
                started_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        await db.commit()
        assert (await client.get(URL)).json()["recent"] is expected

    async def blank_room(*args: object, **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(items=[SimpleNamespace(name=None)], has_more=False)

    async def one_room(*args: object, **kwargs: object) -> SimpleNamespace:
        await db.commit()
        await db.scalar(select(Conversation.id))
        return SimpleNamespace(items=[SimpleNamespace(name="비공개 프로젝트")], has_more=False)

    async def two_pages(*args: object, **kwargs: object) -> SimpleNamespace:
        if not kwargs["offset"]:
            return SimpleNamespace(items=[SimpleNamespace(name=None)], has_more=True)
        await db.commit()
        await db.scalar(select(Conversation.id))
        return SimpleNamespace(items=[SimpleNamespace(name="비공개 프로젝트")], has_more=False)

    async def one_approval(*args: object) -> int:
        return 1

    monkeypatch.setattr(rooms, "list_page", one_room)
    monkeypatch.setattr(service, "pending_count", one_approval)
    assert (await client.get(URL)).json() == {"recent": True, "projects": True, "pending": True}
    monkeypatch.setattr(rooms, "list_page", blank_room)
    assert not (await client.get(URL)).json()["projects"]
    monkeypatch.setattr(rooms, "list_page", two_pages)
    assert (await client.get(URL)).json() == {"recent": True, "projects": True, "pending": True}

    async def unavailable(*args: object, **kwargs: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(rooms, "list_page", unavailable)
    assert (await client.get(URL)).json() == {"recent": True, "projects": False, "pending": True}
    org.settings = with_feature(org.settings, PROJECTS_ROOMS, False)
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    assert (await client.get(URL)).json() == {"recent": False, "projects": False, "pending": True}
    assert not await db.scalar(select(MoldyProfile.id))
    assert (await db.scalars(select(Conversation.id))).all() == [conv.id]
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.get(URL)).status_code == 404


async def test_resume_skips_first_message_suggestions(
    client: AsyncClient, configured: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await client.post("/api/moldy/sessions", json=request())).status_code == 200

    async def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("do not fetch first-message recommendations on an existing main")

    monkeypatch.setattr(rooms, "list_page", unexpected)
    monkeypatch.setattr(service, "pending_count", unexpected)
    assert (await client.get(URL)).json() == {"recent": False, "projects": False, "pending": False}
