"""Run resolution keeps private conversation capabilities out of the bound room thread."""

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_runtime_identity import room_execution_identity
from app.agent_runtime.runtime_config import OrganizationChatConfig
from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.identity import recovery_runtime_digest
from app.config import settings
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.organization import Organization
from app.services import chat_service
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_goal_worker import configure_goal_runtime
from app.services.conversation_run_execution import _settle_personal_conversation
from tests.rooms.room_execution_fixture import seed_unit_room_execution


async def test_room_and_private_config_for_same_requester_and_agent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db)
    actor = rows.actor
    user = CurrentUser(actor.user_id, "private@example.test", "Requester", "Private alias")
    org = await db.get_one(Organization, actor.org_id)
    org.settings = {**(org.settings or {}), "retention": {"archive_days": 30}}
    private = Conversation(
        agent_id=rows.agent.id,
        agent_name_snapshot=rows.agent.name,
        user_id=actor.user_id,
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
        last_activity_at=datetime.now(UTC),
        runtime_policy_snapshot=rows.conversation.runtime_policy_snapshot,
        runtime_policy_version=rows.conversation.runtime_policy_version,
        runtime_policy_hash=rows.conversation.runtime_policy_hash,
        runtime_policy_source=rows.conversation.runtime_policy_source,
    )
    db.add(private)
    await db.commit()
    scope = await room_context_for_run(db, rows.run.id, actor=actor)
    assert "control_version" not in room_execution_identity(scope)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    grants = AsyncMock(return_value=frozenset({"private-allowed"}))
    workflows = AsyncMock(return_value=["private-workflow"])
    monkeypatch.setattr("app.approvals.tool_grants.live", grants)
    monkeypatch.setattr("app.workflows.chat_tool.specs_for_agent", workflows)
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="test-only-key"),
    )
    ordinary = await resolve_agent_context(
        db, private.id, user, context=actor, include_subagents=False
    )
    assert isinstance(ordinary, OrganizationChatConfig)
    assert "Private alias" not in ordinary.system_prompt
    assert "Private alias" in ordinary.model_system_prompt
    assert ordinary.memory_writes_allowed and ordinary.archive_days == 30
    assert ordinary.steer_store and ordinary.tool_grants == {"private-allowed"}
    assert ordinary.workflow_tools == ["private-workflow"]

    cfg = await resolve_agent_context(
        db, rows.conversation.id, user, context=scope, include_subagents=False
    )
    assert isinstance(cfg, OrganizationChatConfig)
    assert cfg.room_execution == scope and cfg.run_path == "chat"
    assert not cfg.user_profile_context
    assert cfg.system_prompt == cfg.model_system_prompt == rows.agent.system_prompt
    assert cfg.memory_writes_allowed is False and cfg.archive_days == 0
    assert cfg.steer_store is None and not cfg.tool_grants
    assert not (cfg.workflow_tools or cfg.async_subagents or cfg.past_conversations)
    assert not cfg.conversation_messages and cfg.thread_id == str(rows.conversation.id)
    assert grants.await_count == workflows.await_count == 1
    rows.run.metadata_json = {"goal_followup_input_id": str(uuid4())}
    cfg.goal_context, cfg.goal_followup = "stale work", True
    await configure_goal_runtime(db, rows.run, cfg)
    assert cfg.goal_context is None and cfg.goal_followup is False
    settle = AsyncMock()
    goal = AsyncMock()
    reply = AsyncMock()
    monkeypatch.setattr("app.services.conversation_run_execution.settle_terminal_steers", settle)
    monkeypatch.setattr("app.services.conversation_goal_worker.reconcile_committed_goal", goal)
    monkeypatch.setattr("app.conversation_messages.service.reply_after_run", reply)
    await _settle_personal_conversation(
        rows.run.id, rows.conversation.id, cfg, has_goal=True, protected=False
    )
    await _settle_personal_conversation(
        uuid4(), private.id, ordinary, has_goal=True, protected=False
    )
    for callback in (settle, goal, reply):
        callback.assert_awaited_once()

    assert await chat_service.get_owned_conversation_with_agent(db, private.id, scope) is None
    assert (
        await chat_service.get_owned_conversation_with_agent(db, rows.conversation.id, actor)
        is None
    )
    with pytest.raises(AppError):
        await resolve_agent_context(
            db, rows.conversation.id, replace(user, id=uuid4()), context=scope
        )

    pinned = replace(cfg, guardrail_resolved=True, resolved_model_credential_id=str(uuid4()))
    private_pin = recovery_runtime_digest(replace(pinned, org_context=actor))
    room_pin = recovery_runtime_digest(pinned)
    assert private_pin and room_pin and room_pin != private_pin
