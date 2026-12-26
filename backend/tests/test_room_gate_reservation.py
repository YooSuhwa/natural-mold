from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, admit_input, require_admitted
from app.conversation_gate.policy import GatePolicy, GateScope
from app.conversation_runs.inbox import UserMessage, admit_inbox_post
from app.conversation_runs.sources import web_input_path
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent


@pytest.mark.parametrize("profile", ["standard", "skill_builder"])
def test_room_has_its_own_input_path(profile: str) -> None:
    assert web_input_path("room", profile) == "room_ingress"


@pytest.mark.parametrize("path", ["room_ingress", "room_output"])
@pytest.mark.parametrize("room_enabled", [True, False])
@pytest.mark.parametrize("web_enabled", [True, False])
async def test_personal_web_cannot_attest_room_content(
    monkeypatch: pytest.MonkeyPatch, path: str, web_enabled: bool, room_enabled: bool
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", web_enabled)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", room_enabled)
    scope = GateScope.from_context(unit_context(TEST_USER_ID), uuid4(), "inbox", "chat", path=path)
    with pytest.raises(GateRejected) as missing:
        await admit_input(GatePolicy(scope.tenant_id, "off"), scope, {})
    assert missing.value.reason is GateReason.STALE_POLICY
    for mode in ("off", "enforce"):
        policy = GatePolicy(scope.tenant_id, mode)
        assert policy.path_status(path, required_detector_ready=True) == (
            mode if room_enabled else "not_applied"
        )
        with pytest.raises(GateRejected) as unsupported:
            await admit(policy, scope, {})
        assert unsupported.value.reason is GateReason.UNSUPPORTED_FIELD
    other = replace(scope, path="other_web_ingress")
    _, proof = await admit_input(GatePolicy(scope.tenant_id, "off"), other, {})
    with pytest.raises(GateRejected) as wrong_path:
        require_admitted(proof, scope, {}, policy_version=proof.policy_version)
    assert wrong_path.value.reason is GateReason.INVALID_ADMISSION


async def test_unchecked_inbox_post_cannot_store_a_hidden_room_input(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = unit_context(TEST_USER_ID)
    cid = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, cid)
    assert conversation is not None
    conversation.source = "room"
    await db.commit()
    personal_post = UserMessage(
        cid, context, "private-web", {"messages": [{"role": "user", "content": "test"}]}, []
    )
    with pytest.raises(GateRejected) as rejected:
        await admit_inbox_post(db, personal_post)
    assert rejected.value.reason is GateReason.STALE_POLICY
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    with pytest.raises(HTTPException) as refused:
        await admit_inbox_post(db, personal_post)
    assert refused.value.status_code == 404
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0
