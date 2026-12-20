from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.migrations.org_authz_v1.contracts import TENANT
from app.models.organization import Tenant
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.tenants.versioning import bump_timestamp
from tests.conftest import AuthSession, register_session
from tests.rooms.management_api_fixture import ROOMS
from tests.rooms.management_api_fixture import member as member
from tests.rooms.test_room_metadata_commands import _input, _result

STARTERS = "/api/moldy/home/starters"
SEARCH = "/api/moldy/candidates/search"


async def test_projects_require_a_visible_named_room_without_recording_commands(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    tenant = await db.get_one(Tenant, TENANT)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()

    async def create_owned_project(who: AuthSession) -> str:
        created = await raw_client.post(ROOMS, json={}, headers=who.headers())
        assert created.status_code == 201
        room_id = created.json()["id"]
        assert not (await raw_client.get(STARTERS)).json()["projects"]
        req = _input(
            room_id,
            {
                "operation": "room_metadata",
                "field": "name",
                "expectedVersion": 0,
                "clientRequestId": str(uuid4()),
                "text": "회의 기록",
            },
        )
        updated = await raw_client.post(
            f"{ROOMS}/{room_id}/commands", json=req, headers=who.headers()
        )
        assert _result(updated)["version"] == 1
        return room_id

    async def counts() -> tuple[int, int]:
        return (
            int(await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) or 0),
            int(await db.scalar(select(func.count()).select_from(RoomEvent)) or 0),
        )

    first = await create_owned_project(member)
    outsider = await register_session(
        raw_client, email="second-room-member@example.com", name="Second"
    )
    second = await create_owned_project(outsider)
    assert first != second
    before = await counts()
    for who, mine, hidden in [(member, first, second), (outsider, second, first)]:
        who.apply(raw_client)
        result = await raw_client.get(STARTERS)
        assert result.status_code == 200, result.text
        assert result.json()["projects"] is True
        assert (
            mine not in result.text and hidden not in result.text and "회의 기록" not in result.text
        )
        query = {"trigger": "+", "query": "회의 기록", "kinds": ["room"], "intent_hint": "view"}
        items = await raw_client.post(SEARCH, json=query, headers=who.headers())
        assert items.status_code == 200
        assert [item["id"] for item in items.json()["items"]] == [mine]
        assert (
            hidden not in items.text
            and (await raw_client.get(f"{ROOMS}/{hidden}")).status_code == 404
        )
    assert await counts() == before
