from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.moldy import MoldyContext, MoldyProfile
from app.models.organization import Organization
from tests.authz.unit_scope_fixture import TEST_ORG_ID, ensure_unit_scope
from tests.conftest import make_model, override_get_current_user

HOME = "/api/moldy/home"
SESSIONS = "/api/moldy/sessions"


def request():
    return {"request_id": str(uuid4()), "mode": "main", "intent": "send", "expected_generation": 0}


@pytest.fixture
async def configured(db, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    await ensure_unit_scope(db, await override_get_current_user())
    model = await make_model(
        db, provider="e2e_scripted", model_name="document-artifact-scripted", is_default=True
    )
    await db.commit()
    return model.id


async def test_home_no_write_and_first_two_sessions_restore(db, client, configured):
    for _ in range(3):
        home = await client.get(HOME)
        assert home.status_code == 200, home.text
        assert home.json()["main_conversation_id"] is None
        assert home.headers["cache-control"] == "no-store"
    for table in (Agent, MoldyProfile, Conversation):
        assert await db.scalar(select(func.count()).select_from(table)) == 0
    body = request()
    first = await client.post(SESSIONS, json=body)
    assert first.status_code == 200, first.text
    for data in (body, {**request(), "intent": "upload"}):
        assert (await client.post(SESSIONS, json=data)).json() == first.json()
    home = (await client.get(HOME)).json()
    assert home["execution_conversation_id"] == first.json()["conversation_id"]
    assert home["agent_id"] == first.json()["agent_id"]
    assert home["capabilities"]["protected_text_actions"] == []
    assert (await client.get("/api/agents/summary")).json() == []
    assert (await client.get("/api/agents")).json() == []
    assert (
        await client.put("/api/agents/" + home["agent_id"], json={"name": "changed"})
    ).status_code == 404
    assert (await client.delete("/api/agents/" + home["agent_id"])).status_code == 404
    for table in (Agent, MoldyProfile, Conversation, MoldyContext):
        assert await db.scalar(select(func.count()).select_from(table)) == 1
    assert (await db.scalars(select(Conversation))).one().source == "draft"
    assert (await client.post(SESSIONS, json={**body, "intent": "upload"})).status_code == 409
    assert (
        await client.post(SESSIONS, json={**request(), "expected_generation": 1})
    ).status_code == 409


async def test_separate_request_and_generation_are_independent(db, client, configured):
    separate = {"request_id": str(uuid4()), "mode": "separate", "intent": "send"}
    first = await client.post(SESSIONS, json=separate)
    assert first.status_code == 200, first.text
    assert (await client.post(SESSIONS, json=separate)).json() == first.json()
    second = await client.post(SESSIONS, json={**separate, "request_id": str(uuid4())})
    assert first.json()["conversation_id"] != second.json()["conversation_id"]
    access = await client.get(f"/api/agents/{first.json()['agent_id']}")
    assert access.status_code == 200
    runner = access.json()
    assert runner["moldy_home"] is True
    assert runner["view"] == "runner"
    assert runner["my_permissions"] == ["can_run"]
    assert not {"tools", "system_prompt", "model", "access", "access_revision"}.intersection(runner)
    assert (await client.get(HOME)).json()["main_conversation_id"] is None
    assert await db.scalar(select(func.count()).select_from(Conversation)) == 2


async def test_model_and_org_restriction_fail_closed_then_recover(db, client, configured):
    assert (
        await client.post(SESSIONS, json={**request(), "model_id": str(uuid4())})
    ).status_code == 404
    assert (
        await client.post(SESSIONS, json={**request(), "reasoning": "unavailable"})
    ).status_code == 422
    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.get(HOME)).json()["status"] == "restricted"
    assert (await client.post(SESSIONS, json=request())).status_code == 404
    assert await db.scalar(select(func.count()).select_from(Agent)) == 0
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert (await client.post(SESSIONS, json=request())).status_code == 200


async def test_no_model_does_not_allocate_agent(db, client):
    assert (await client.get(HOME)).json()["status"] == "setup_required"
    assert (await client.post(SESSIONS, json=request())).status_code == 409
    assert await db.scalar(select(func.count()).select_from(Agent)) == 0


async def test_two_devices_extend_expiry_only_for_new_activity(db, client, configured):
    from datetime import UTC, datetime, timedelta

    from app.authz.platform_scope import PlatformScope
    from app.schemas.conversation_scope import DraftConversationCleanup
    from app.services.chat_service import gc_orphan_draft_conversations

    cleanup = DraftConversationCleanup(PlatformScope(), 1)
    first = {**request(), "intent": "upload"}
    original = (await client.post(SESSIONS, json=first)).json()
    conv = (await db.scalars(select(Conversation))).one()
    now = datetime.now(UTC)
    conv.last_activity_at = now - timedelta(hours=23)
    conv.created_at = conv.last_activity_at.replace(tzinfo=None)
    await db.commit()
    other = {**request(), "intent": "upload"}
    assert (await client.post(SESSIONS, json=other)).json() == original
    await db.refresh(conv)
    assert conv.last_activity_at.replace(tzinfo=UTC) >= now
    conv.created_at -= timedelta(hours=24)
    conv.last_activity_at = now - timedelta(hours=23, minutes=59)
    await db.commit()
    assert await gc_orphan_draft_conversations(db, cleanup) == 0
    assert (await client.get(HOME)).json()["main_generation"] == 0
    conv.last_activity_at = now - timedelta(hours=24)
    await db.commit()
    assert (await client.post(SESSIONS, json=other)).json() == original
    assert await gc_orphan_draft_conversations(db, cleanup) == 1
    assert (await client.get(HOME)).json()["main_generation"] == 1
    assert (await client.post(SESSIONS, json=first)).status_code == 409
    for model in (Conversation, MoldyContext):
        assert await db.scalar(select(func.count()).select_from(model)) == 0
    a, b = [
        (await client.post(SESSIONS, json={**request(), "expected_generation": 1})).json()
        for _ in range(2)
    ]
    assert a["conversation_id"] == b["conversation_id"] != original["conversation_id"]
    assert a["agent_id"] == original["agent_id"]


async def test_explicit_delete_advances_generation_and_preserves_separate(
    db, client, configured, monkeypatch
):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", AsyncMock())
    old = (await client.post(SESSIONS, json=request())).json()
    body = {"request_id": str(uuid4()), "mode": "separate", "intent": "send"}
    separate = (await client.post(SESSIONS, json=body)).json()
    deleted = await client.delete("/api/conversations/" + old["conversation_id"])
    assert deleted.status_code in (200, 204), deleted.text
    assert (await client.get(HOME)).json()["main_generation"] == 1
    assert (await client.post(SESSIONS, json=request())).status_code == 409
    assert (await client.post(SESSIONS, json=body)).json()["conversation_id"] == separate[
        "conversation_id"
    ]


async def test_marker_ignores_names_and_cannot_be_overridden(db, client, configured):
    from uuid import UUID

    from sqlalchemy.orm import aliased

    from app.authz.moldy_scope import unmanaged_agent
    from app.authz.share_targets import SHARE_TYPES, load_target
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    data = (await client.post(SESSIONS, json=request())).json()
    managed = await db.get_one(Agent, UUID(data["agent_id"]))
    regular = Agent(
        name="몰디",
        model_id=configured,
        system_prompt="same",
        user_id=managed.user_id,
        org_id=managed.org_id,
        tenant_id=managed.tenant_id,
    )
    db.add(regular)
    await db.commit()
    assert managed.is_moldy_managed is True
    assert regular.is_moldy_managed is False
    assert (managed.runtime_profile, managed.identity_mode) == ("standard", "fixed")
    ctx = unit_context(TEST_USER_ID)
    assert await load_target(db, ctx, SHARE_TYPES["agent"], managed.id) is None
    assert await load_target(db, ctx, SHARE_TYPES["agent"], regular.id) is regular
    alias = aliased(Agent)
    assert list(await db.scalars(select(alias.id).where(unmanaged_agent(alias)))) == [regular.id]
    assert list(await db.scalars(select(Agent.id).where(unmanaged_agent()))) == [regular.id]
    for target, marker in ((managed, False), (regular, True)):
        res = await client.put(f"/api/agents/{target.id}", json={"is_moldy_managed": marker})
        assert res.status_code == 422
        await db.refresh(target)
        assert target.is_moldy_managed is not marker
    assert (await client.get(HOME)).json()["agent_id"] == str(managed.id)


async def test_two_uploads_follow_last_draft_activity_and_release_files(
    db, client, configured, monkeypatch, tmp_path
):
    from datetime import UTC, datetime, timedelta
    from unittest.mock import Mock
    from uuid import UUID

    from app.authz.platform_scope import PlatformScope
    from app.config import settings
    from app.models.message_attachment import MessageAttachment
    from app.schemas.conversation_scope import DraftConversationCleanup
    from app.services import moldy_retention, moldy_sessions
    from app.services.chat import attachments
    from app.services.chat_service import gc_orphan_attachments, gc_orphan_draft_conversations

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "moldy-eg-e"))
    cleanup = DraftConversationCleanup(PlatformScope(), 24)
    started = datetime.now(UTC)
    tick = Mock(wraps=datetime)
    for module in (moldy_retention, moldy_sessions, attachments):
        monkeypatch.setattr(module, "datetime", tick)

    async def upload(at, filename):
        tick.now.return_value = at
        session = await client.post(SESSIONS, json={**request(), "intent": "upload"})
        assert session.status_code == 200, session.text
        result = await client.post(
            "/api/uploads", files={"file": (filename, b"synthetic document", "text/plain")}
        )
        assert result.status_code == 201, result.text
        item = await db.get_one(MessageAttachment, UUID(result.json()["id"]))
        item.created_at = at.replace(tzinfo=None)
        await db.commit()
        return session.json()["conversation_id"], result.json()["url"]

    first, old = await upload(started, "first.txt")
    last = started + timedelta(hours=23)
    second, current = await upload(last, "replacement.txt")
    assert first == second and old != current
    tick.now.return_value = started + timedelta(hours=24, seconds=1)
    assert await gc_orphan_attachments(db, retention_hours=24) == 1
    assert (await client.get(old)).status_code == 404
    assert (await client.get(current)).content == b"synthetic document"
    tick.now.return_value = last + timedelta(hours=24) - timedelta(seconds=1)
    assert await gc_orphan_attachments(db, retention_hours=24) == 0
    assert await gc_orphan_draft_conversations(db, cleanup) == 0
    assert (await client.get(HOME)).json()["main_generation"] == 0
    tick.now.return_value = last + timedelta(hours=24, seconds=1)
    assert await gc_orphan_attachments(db, retention_hours=24) == 1
    assert await gc_orphan_draft_conversations(db, cleanup) == 1
    assert (await client.get(current)).status_code == 404
    assert not await db.scalar(select(MessageAttachment.id))
    assert not await db.scalar(select(MoldyContext.id))
    assert (await client.get(HOME)).json()["main_generation"] == 1
    assert await gc_orphan_draft_conversations(db, cleanup) == 0
    assert await gc_orphan_attachments(db, retention_hours=24) == 0
