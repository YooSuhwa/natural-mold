from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.schemas.conversation_gate import ConversationGateConfig
from app.services.thread_branch_service import MessageTree, MessageTreeNode
from tests.conftest import make_user
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import _endpoint, _remote_predecessor
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import context_command, input_for_command
from tests.test_conversation_gate_web_input_shapes import _publish_policy


@pytest.mark.usefixtures("detached_reader")
@pytest.mark.parametrize("protected", [True, False])
@pytest.mark.parametrize("withdrawal", ["remove", "other_owner", "restore"])
async def test_queue_rechecks_referenced_conversation_for_reads_and_mutations(
    db: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    protected: bool,
    withdrawal: str,
) -> None:
    title = "Sample library"
    cid = await seed_conversation_with_agent()
    origin = await seed_conversation_with_agent(
        conv_title=title, agent_name="Source agent", model_name="fixture-source"
    )
    active = await _remote_predecessor(db, cid)
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="enforce" if protected else "off",
            prohibit_original=protected,
            required_detector="common",
        ),
    )

    async def tree(*args: object, **kwargs: object) -> MessageTree:
        return MessageTree(
            nodes=[
                MessageTreeNode(
                    message=HumanMessage(content="Sample transcript", id=str(uuid4())),
                    parent_id=None,
                    introduced_by_checkpoint_id="src",
                )
            ],
            active_tip_message_id=None,
            active_checkpoint_id="src",
        )

    monkeypatch.setattr("app.services.thread_branch_service.build_message_tree", tree)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: object())
    command = context_command(cid, origin, "reference")
    command["forwardedProps"]["moldy"]["resourceContext"]["resources"] = [
        {"kind": "conversation", "id": str(origin), "label": title}
    ]
    assert (await client.post(_endpoint(cid), json=command)).status_code == 200
    row = await input_for_command(db, cid, "reference")
    base = f"/api/conversations/{cid}/run-inputs"
    item_id = row.id
    stored = deepcopy(row.input_payload)
    assert str(origin) in str(stored) and title in str(stored)
    before = await client.get(base)
    assert before.status_code == 200
    assert str(origin) in before.text and title in before.text
    assert "Sample transcript" not in before.text
    inbox = f"/api/conversations/{cid}/inbox"
    assert "use context" in (await client.get(inbox)).text
    source = await db.get_one(Conversation, origin)
    owner = source.user_id
    if withdrawal == "remove":
        await db.delete(source)
    else:
        source.user_id = (await make_user(db)).id
    await db.commit()
    if not protected:
        promotion = await client.post(f"{base}/{item_id}/promote", json={"expected_revision": 1})
        assert promotion.status_code == 404
        assert title not in promotion.text and str(origin) not in promotion.text
        await db.refresh(active)
        await db.refresh(row)
        assert active.cancel_requested_at is None
        assert row.revision == 1 and row.priority == 0
    response = await client.get(base)
    assert response.status_code == 200
    assert title not in response.text and str(origin) not in response.text
    waiting = await client.get(inbox)
    assert waiting.status_code == 200 and waiting.json()[0]["text"] is None
    hidden = response.json()["items"][0]
    assert hidden["id"] == str(item_id)
    assert hidden["input_payload"] == {}
    assert hidden["resource_context"] == []
    assert hidden["attachment_ids"] == []
    assert hidden["protected_text_actions"] == []
    assert hidden["connection_wait"] is None
    assert hidden["expected_predecessor_run_id"] is None
    await db.refresh(row)
    assert row.input_payload == stored and row.revision == 1 and row.status == "pending"
    if withdrawal == "restore":
        source.user_id = owner
        await db.commit()
        restored = await client.get(base)
        assert title in restored.text and str(origin) in restored.text
        assert "use context" in (await client.get(inbox)).text
        if not protected:
            promotion = await client.post(
                f"{base}/{item_id}/promote", json={"expected_revision": 1}
            )
            assert promotion.status_code == 200
            await db.refresh(active)
            await db.refresh(row)
            assert active.cancel_requested_at is not None and row.revision == 2
        return
    for response in (
        await client.get(base),
        await client.get(base, params={"input_id": str(item_id)}),
        await client.delete(f"{base}/{item_id}", params={"expected_revision": 1}),
    ):
        assert response.status_code == 200
        assert str(item_id) in response.text
        assert title not in response.text and str(origin) not in response.text
        assert "Sample transcript" not in response.text
    await db.refresh(row)
    assert row.status == "canceled"
    assert row.input_payload == stored


@pytest.mark.parametrize("route", ["run-inputs", "inbox"])
async def test_queue_rechecks_policy_when_protection_starts_during_read(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from app.services import conversation_gate_queue_display as display
    from app.services import conversation_run_queue_service
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    cid = await seed_conversation_with_agent()
    marker = "queue-sample@example.invalid"
    await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=cid,
        context=unit_context(TEST_USER_ID),
        client_request_id="before-enforcement",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": marker}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    read = display._read_policy

    async def publish_after_read(*args, **kwargs):
        result = await read(*args, **kwargs)
        if result is None or result.mode == "off":
            await _publish_policy(
                db, ConversationGateConfig(web_mode="enforce", prohibit_original=True)
            )
        return result

    monkeypatch.setattr(display, "_read_policy", publish_after_read)
    response = await client.get(f"/api/conversations/{cid}/{route}")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CONVERSATION_GATE_STALE_POLICY"
    assert marker not in response.text


@pytest.mark.usefixtures("detached_reader", "legacy_skill_policy")
@pytest.mark.parametrize("protected", [True, False])
@pytest.mark.parametrize("operation", ["display", "promote"])
async def test_revoked_skill_reference_stays_out_of_queue_responses(
    db: AsyncSession, client: AsyncClient, tmp_path: Path, protected: bool, operation: str
) -> None:
    import hashlib

    from app.models.skill import AgentSkillLink, Skill
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
    from tests.conftest import TEST_USER_ID

    cid = await seed_conversation_with_agent()
    active = await _remote_predecessor(db, cid)
    path = tmp_path / "SKILL.md"
    path.write_text("Reference body", encoding="utf-8")
    label = "Sample resource"
    skill = Skill(
        user_id=TEST_USER_ID,
        name=label,
        slug="sample-reference",
        kind="text",
        storage_path=str(path),
        content_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        size_bytes=path.stat().st_size,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(skill)
    await db.flush()
    link = AgentSkillLink(agent_id=active.agent_id, skill_id=skill.id)
    db.add(link)
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="enforce" if protected else "off",
            prohibit_original=protected,
            required_detector="common",
        ),
    )
    command = context_command(cid, skill.id, "sample-resource")
    command["forwardedProps"]["moldy"]["resourceContext"]["resources"] = [
        {"kind": "skill", "id": str(skill.id), "label": label}
    ]
    assert (await client.post(_endpoint(cid), json=command)).status_code == 200
    row = await input_for_command(db, cid, "sample-resource")
    original = deepcopy(row.input_payload)
    base = f"/api/conversations/{cid}/run-inputs"
    fresh = await client.get(base)
    sid = str(skill.id)
    assert fresh.status_code == 200 and sid in fresh.text and label in fresh.text
    assert "Reference body" not in fresh.text
    inbox = f"/api/conversations/{cid}/inbox"
    assert "use context" in (await client.get(inbox)).text
    await db.delete(link)
    await db.commit()
    waiting = await client.get(inbox)
    assert waiting.status_code == 200 and waiting.json()[0]["text"] is None
    if operation == "promote":
        promoted = await client.post(f"{base}/{row.id}/promote", json={"expected_revision": 1})
        assert promoted.status_code == (422 if protected else 404)
        assert sid not in promoted.text and label not in promoted.text
        await db.refresh(active)
        assert active.cancel_requested_at is None
        await db.refresh(row)
        assert row.revision == 1 and row.priority == 0
        db.add(AgentSkillLink(agent_id=active.agent_id, skill_id=skill.id))
        await db.commit()
        restored = await client.get(base)
        assert restored.status_code == 200 and sid in restored.text and label in restored.text
        assert "use context" in (await client.get(inbox)).text
        if not protected:
            retry = await client.post(f"{base}/{row.id}/promote", json={"expected_revision": 1})
            assert retry.status_code == 200
            await db.refresh(active)
            await db.refresh(row)
            assert active.cancel_requested_at is not None and row.revision == 2
    else:
        for response in (
            await client.get(base),
            await client.get(base, params={"input_id": str(row.id)}),
            await client.delete(f"{base}/{row.id}", params={"expected_revision": 1}),
        ):
            assert response.status_code == 200
            assert str(row.id) in response.text
            assert sid not in response.text and label not in response.text
            assert "Reference body" not in response.text and "use context" not in response.text
    await db.refresh(row)
    assert row.input_payload == original
