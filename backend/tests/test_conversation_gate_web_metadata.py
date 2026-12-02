from __future__ import annotations

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.conversation_gate import metadata
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.metadata import VisibleTitles
from app.conversation_gate.policy import GatePolicy, current_web_output_policy
from app.models.audit_event import AuditEvent
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_conversations_router import _seed_agent, _seed_conversation_with_title

pytestmark = pytest.mark.asyncio
_EMAIL = "history.fixture@example.org"


async def _publish(*, config: ConversationGateConfig) -> None:
    async with TestSession() as db:
        tenant = await db.get(Tenant, TEST_TENANT_ID)
        assert tenant is not None
        tenant.settings = {
            **(tenant.settings or {}),
            SETTINGS_KEY: config.model_dump(),
            WEB_PUBLISHED_KEY: True,
        }
        await db.commit()


async def test_strengthened_policy_protects_sidebar_search_detail_and_run_metadata(
    client: AsyncClient,
) -> None:
    agent, _ = await _seed_agent()
    title = f"History {_EMAIL}"
    cid = await _seed_conversation_with_title(agent, title)
    older = await _seed_conversation_with_title(agent, title)
    async with TestSession() as db:
        run = ConversationRun(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            user_id=TEST_USER_ID,
            agent_id=agent,
            conversation_id=cid,
            source="chat",
            status="running",
            is_active=True,
            input_preview=_EMAIL,
            error_message=_EMAIL,
        )
        db.add(run)
        await db.commit()
        rid = run.id
    path = f"/api/conversations/{cid}"
    assert (await client.get(path)).json()["title"] == title
    assert (await client.get(f"{path}/runs/active")).json()["input_preview"] == _EMAIL
    await _publish(config=ConversationGateConfig(web_mode="enforce"))
    agent_list = f"/api/agents/{agent}/conversations"
    for url in (path, agent_list, agent_list + "/page", "/api/conversations/page"):
        result = await client.get(url)
        assert result.status_code == 200
        assert _EMAIL not in result.text and "[이메일]" in result.text
    for url in (f"{path}/runs/active", f"{path}/runs/{rid}"):
        result = await client.get(url)
        assert result.status_code == 200
        assert result.json()["id"] == str(rid)
        assert _EMAIL not in result.text
    for url in (agent_list + "/page", "/api/conversations/page"):
        hidden = await client.get(url, params={"q": "history.fixture"})
        assert hidden.json()["items"] == []
        first = await client.get(url, params={"q": "[이메일]", "limit": 1})
        cursor = first.json()["next_cursor"]
        assert cursor is not None
        second = await client.get(url, params={"q": "[이메일]", "limit": 1, "cursor": cursor})
        assert second.json()["next_cursor"] is None
        assert {page.json()["items"][0]["id"] for page in (first, second)} == {str(cid), str(older)}
    for result in (
        await client.post(path + "/read"),
        await client.patch(path, json={"is_pinned": True}),
    ):
        assert result.status_code == 200
        assert result.json()["title"] == "History [이메일]"
    canceled = await client.post(f"{path}/runs/{rid}/cancel")
    assert canceled.status_code == 200 and _EMAIL not in canceled.text
    async with TestSession() as db:
        names = list(
            (
                await db.scalars(
                    select(AuditEvent.target_name_snapshot).where(
                        AuditEvent.target_id == str(cid),
                        AuditEvent.action.in_(["conversation.mark_read", "conversation.update"]),
                    )
                )
            ).all()
        )
        assert names == [None, None]


async def test_title_projection_omits_blocked_and_incompletely_stored_auto_titles() -> None:
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce", action="block")
    titles = VisibleTitles(policy)
    assert await titles.title(_EMAIL) is None
    assert await titles.title("safe historical title") == "safe historical title"
    truncated = ("previous letters " * 2 + _EMAIL)[:37] + "..."
    assert await titles.title(truncated) is None


async def test_detector_unavailable_never_publishes_historical_title(
    client: AsyncClient,
) -> None:
    agent, _ = await _seed_agent()
    cid = await _seed_conversation_with_title(agent, _EMAIL)
    path = f"/api/conversations/{cid}"
    await _publish(config=ConversationGateConfig(web_mode="enforce", required_detector="kr_model"))
    result = await client.get(path)
    assert result.status_code == 503 and _EMAIL not in result.text
    ack = await client.post(path + "/read")
    assert ack.status_code == 200 and ack.json()["title"] is None


@pytest.mark.parametrize("published", [None, False, "false", True])
async def test_unpublished_reads_do_not_resolve_unrelated_guardrail_settings(
    client: AsyncClient,
    published: bool | str | None,
) -> None:
    await _seed_agent()
    async with TestSession() as db:
        tenant = await db.get(Tenant, TEST_TENANT_ID)
        assert tenant is not None
        tenant.settings = {
            "guardrails": {"mode": "enforced", "default_template": "company:missing"},
            SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
            **({WEB_PUBLISHED_KEY: published} if published is not None else {}),
        }
        await db.commit()
        if published is None or published is False:
            assert await current_web_output_policy(db, tenant.id) is None
        else:
            with pytest.raises(GateRejected) as error:
                await current_web_output_policy(db, tenant.id)
            assert error.value.reason == GateReason.STALE_POLICY


async def test_policy_publication_during_sidebar_inspection_rejects_stale_page(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, _ = await _seed_agent()
    await _seed_conversation_with_title(agent, _EMAIL)
    await _publish(config=ConversationGateConfig(web_mode="observe"))
    inspect = metadata.inspect_text

    async def inspect_and_publish(policy: GatePolicy, text: str, **kwargs) -> str:
        result = await inspect(policy, text, **kwargs)
        if policy.mode == "observe":
            assert result == text
            await _publish(config=ConversationGateConfig(web_mode="enforce"))
        return result

    monkeypatch.setattr(metadata, "inspect_text", inspect_and_publish)
    first = await client.get("/api/conversations/page")
    assert first.status_code == 503
    assert first.json()["error"]["code"] == GateReason.STALE_POLICY.value
    assert _EMAIL not in first.text
    retried = await client.get("/api/conversations/page")
    assert retried.status_code == 200
    assert retried.headers["cache-control"] == "private, no-store"
    assert retried.json()["items"][0]["title"] == "[이메일]"
