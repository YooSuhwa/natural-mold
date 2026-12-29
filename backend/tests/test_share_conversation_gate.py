from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from httpx import AsyncClient

from app.config import settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.organization import Tenant
from app.schemas.conversation import MessageResponse
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession
from tests.test_share_artifacts_router import _create_artifact

pytestmark = pytest.mark.usefixtures("share_saver")

MARKER = "shared@example.invalid"


async def _publish(*, enabled: bool, model: bool = False) -> None:
    async with TestSession() as db, db.begin():
        tenant = await db.get_one(Tenant, TEST_TENANT_ID)
        policy = ConversationGateConfig(
            web_mode="enforce" if enabled else "off",
            required_detector="kr_model" if model else "common",
        )
        tenant.settings = {
            **tenant.settings,
            SETTINGS_KEY: policy.model_dump(),
            WEB_PUBLISHED_KEY: enabled,
        }


@pytest.mark.parametrize("implicit", [False, True])
@pytest.mark.usefixtures("automatic_web_protection")
async def test_policy_publication_covers_cached_public_messages_and_old_file_urls(
    client: AsyncClient,
    raw_client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    implicit: bool,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "store"))
    mid = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    cid, aid = await _create_artifact(
        tmp_path,
        assistant_msg_id="share",
        filename="report.md",
        content=MARKER,
        linked_message_ids=[str(mid)],
    )
    async with TestSession() as db, db.begin():
        conversation = await db.get_one(Conversation, UUID(cid))
        conversation.title = f"Title {MARKER}"
        assert conversation.agent_id
        agent = await db.get_one(Agent, conversation.agent_id)
        agent.description = MARKER
    row = MessageResponse(
        id=mid,
        conversation_id=UUID(cid),
        role="assistant",
        content=f"Contact {MARKER}",
        created_at=datetime.now(UTC),
    )
    monkeypatch.setattr(
        "app.services.chat_service.list_messages_from_checkpointer", AsyncMock(return_value=[row])
    )
    token = (await client.post(f"/api/conversations/{cid}/share")).json()["share_token"]
    root = f"/api/shares/{token}"
    file = f"{root}/artifacts/{aid}"
    for path in (root, root + "/messages", file + "/download"):
        assert MARKER in (await raw_client.get(path)).text

    if implicit:
        async with TestSession() as db, db.begin():
            tenant = await db.get_one(Tenant, TEST_TENANT_ID)
            tenant.settings = {
                k: v
                for k, v in tenant.settings.items()
                if k not in {SETTINGS_KEY, WEB_PUBLISHED_KEY}
            }
    else:
        await _publish(enabled=True)
        monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    for path in (root, root + "/messages"):
        response = await raw_client.get(path)
        assert response.status_code == 200, response.text
        assert MARKER not in response.text
        assert "Contact " in response.json()["messages"][0]["content"]
        assert response.headers["cache-control"] == "private, no-store"
    assert (await raw_client.get(root + "/artifacts")).json() == []
    for suffix in ("", "/content", "/download"):
        denied = await raw_client.get(file + suffix)
        assert denied.status_code == 404
        assert MARKER not in denied.text
        assert denied.headers["cache-control"] == "private, no-store"

    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    await _publish(enabled=True, model=True)
    for path in (root, root + "/messages"):
        denied = await raw_client.get(path)
        assert denied.status_code == 503
        assert MARKER not in denied.text
    await _publish(enabled=False)
    assert (await raw_client.get(file + "/download")).text == MARKER


@pytest.mark.parametrize("suffix", ["", "/messages"])
async def test_first_publication_during_share_read_cannot_fill_cache(
    client: AsyncClient, raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services import share_cache
    from tests.artifact_test_helpers import seed_artifact_conversation

    cid, _ = await seed_artifact_conversation()
    token = (await client.post(f"/api/conversations/{cid}/share")).json()["share_token"]

    async def publish(db: AsyncSession, *_args: object, **_kwargs: object) -> list[MessageResponse]:
        await db.execute(
            update(Tenant)
            .where(Tenant.id == TEST_TENANT_ID)
            .values(
                settings={
                    SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
                    WEB_PUBLISHED_KEY: True,
                }
            )
        )
        return []

    monkeypatch.setattr("app.services.chat_service.list_messages_from_checkpointer", publish)
    response = await raw_client.get(f"/api/shares/{token}{suffix}")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"
    assert share_cache.get_snapshot(token, None) is None
    assert share_cache.get_envelope(token, None) is None


async def test_link_revoked_during_file_listing_hides_metadata(
    client: AsyncClient, raw_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.share_link import ShareLink

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "store"))
    mid = UUID("aaaaaaab-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    cid, _ = await _create_artifact(
        tmp_path,
        assistant_msg_id="share",
        filename="revoked.md",
        content=MARKER,
        linked_message_ids=[str(mid)],
    )
    token = (await client.post(f"/api/conversations/{cid}/share")).json()["share_token"]

    async def revoke(db: AsyncSession, *_args: object, **_kwargs: object) -> list[MessageResponse]:
        await db.execute(
            update(ShareLink)
            .where(ShareLink.share_token == token)
            .values(revoked_at=datetime.now(UTC))
        )
        return [
            MessageResponse(
                id=mid,
                conversation_id=UUID(cid),
                role="assistant",
                content="File",
                created_at=datetime.now(UTC),
            )
        ]

    monkeypatch.setattr("app.services.chat_service.list_messages_from_checkpointer", revoke)
    response = await raw_client.get(f"/api/shares/{token}/artifacts")
    assert response.status_code == 404
    assert "revoked.md" not in response.text
