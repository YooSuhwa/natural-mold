from dataclasses import replace
from typing import Literal
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import OrganizationChatConfig
from app.chat_recovery.identity import recovery_runtime_digest
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
from app.services.conversation_stream_service import with_user_display_name_context
from tests.agent_runtime.test_chat_recovery_identity import _config
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import override_get_current_user
from tests.test_conversations_router import _seed_agent
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_chat_profile_waits_for_pinned_policy(
    db: AsyncSession, client: AsyncClient, action: Literal["redact", "block"]
) -> None:
    agent_id, _ = await _seed_agent(with_credential=True)
    response = await client.post(f"/api/agents/{agent_id}/conversations", json={"title": "Agenda"})
    assert response.status_code == 201
    await _assert_pinned_profile(db, UUID(response.json()["id"]), action)


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_automatic_profile_waits_for_pinned_policy(
    db: AsyncSession, main_run: dict, action: Literal["redact", "block"]
) -> None:
    await _assert_pinned_profile(db, UUID(main_run["conversation_id"]), action)


async def _assert_pinned_profile(
    db: AsyncSession, conversation_id: UUID, action: Literal["redact", "block"]
) -> None:
    user = replace(await override_get_current_user(), display_name="김서윤")
    ctx = unit_context(user.id)
    await ensure_conversation_runtime_policy(db, ConversationPolicyTarget(conversation_id, ctx))
    await db.commit()
    cfg = await resolve_agent_context(
        db, conversation_id, user, context=ctx, include_subagents=False
    )
    assert isinstance(cfg, OrganizationChatConfig)
    assert "김서윤" not in cfg.system_prompt and "김서윤" not in repr(cfg)
    personalized = with_user_display_name_context(cfg.system_prompt, user)
    assert "김서윤" in personalized and cfg.model_system_prompt == personalized
    policy = GatePolicy(ctx.tenant_id, "enforce", action, surface="web_chat")
    cfg.conversation_gate = policy
    assert cfg.model_system_prompt == cfg.system_prompt
    explicit = replace(cfg, system_prompt=personalized)
    assert explicit.model_system_prompt == personalized
    minimum = CompanyMinimum("egress", ("common",), None, "block")
    for pinned in (
        replace(policy, mode="observe", minimums=(minimum,)),
        replace(policy, surface="room_text", mode="off"),
    ):
        assert replace(cfg, conversation_gate=pinned).model_system_prompt == cfg.system_prompt
    for mode in ("off", "observe"):
        plain = replace(cfg, conversation_gate=replace(policy, mode=mode))
        assert plain.model_system_prompt == personalized


def test_recovery_pin_tracks_only_the_profile_consumed_by_the_model():
    cfg = OrganizationChatConfig(**vars(_config()), archive_days=0, user_profile_context="ABC")
    old = replace(cfg, user_profile_context="", system_prompt="test\n\nABC")
    pin = recovery_runtime_digest(old)
    assert pin is not None and recovery_runtime_digest(cfg) == pin
    assert recovery_runtime_digest(replace(cfg, user_profile_context="XYZ")) != pin
    cfg.conversation_gate = GatePolicy(cfg.org_context.tenant_id, "enforce", surface="web_chat")
    protected = recovery_runtime_digest(cfg)
    assert protected is not None and protected != pin
    assert recovery_runtime_digest(replace(cfg, user_profile_context="XYZ")) == protected
    assert recovery_runtime_digest(replace(cfg, system_prompt="other")) != protected
