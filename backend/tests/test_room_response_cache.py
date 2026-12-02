"""Cookie-backed room metadata and authorization responses must not be cached."""

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.migrations.org_authz_v1.contracts import ORG, TENANT
from app.models.organization import Tenant
from tests.conftest import AuthSession, register_session
from tests.rooms.management_api_fixture import ROOMS, member

__all__ = ["member"]


async def test_room_reads_and_invite_directory_disallow_caching(
    raw_client: AsyncClient, member: AuthSession
) -> None:
    created = await raw_client.post(ROOMS, headers=member.headers(), json={})
    assert created.status_code == 201, created.text
    assert created.headers["cache-control"] == "private, no-store"
    path = f"{ROOMS}/{created.json()['id']}"
    for url in (ROOMS, path, f"{path}/participants", f"/api/orgs/{ORG}/principals?q=Room"):
        response = await raw_client.get(url)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store", url

    health = await raw_client.get("/api/health")
    assert health.status_code == 200
    assert "cache-control" not in health.headers


async def test_hidden_and_feature_disabled_room_responses_disallow_caching(
    raw_client: AsyncClient, db: AsyncSession, member: AuthSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = await raw_client.post(ROOMS, headers=member.headers(), json={})
    assert created.status_code == 201, created.text
    room_id = created.json()["id"]
    path = f"{ROOMS}/{room_id}"
    tenant = await db.get(Tenant, TENANT)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()
    history = await raw_client.get(path)
    assert history.status_code == 200 and history.json()["permissions"] == ["can_view"]
    assert history.headers["cache-control"] == "private, no-store"
    denied = await raw_client.post(f"{path}/archive", headers=member.headers())
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "ROOM_READ_ONLY"
    assert denied.headers["cache-control"] == "private, no-store"

    outsider = await register_session(raw_client, email="room-cache-peer@example.com", name="Peer")
    for url in (path, f"/api/resources/room/{room_id}/access"):
        hidden = await raw_client.get(url)
        assert hidden.status_code == 404, hidden.text
        assert hidden.headers["cache-control"] == "private, no-store", url
    missing = await raw_client.delete(f"/api/grants/{uuid4()}", headers=outsider.headers())
    assert missing.status_code == 404, missing.text
    assert missing.headers["cache-control"] == "private, no-store"

    member.apply(raw_client)
    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    stopped = await raw_client.get(path)
    assert stopped.status_code == 404, stopped.text
    assert stopped.headers["cache-control"] == "private, no-store"
