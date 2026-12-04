"""A mounted skill keeps only the active connection of the account executing it."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_skill_connections import RoomSkillConnection, recheck_skill_connections
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.room_execution_scope import room_context_for_run
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.credentials import tenant_encryption
from app.credentials.run_subject import subject_for_agent
from app.exceptions import AppError
from app.marketplace.skill_runtime import (
    SkillRuntimeDescriptor,
    SkillToolContext,
    resolve_runtime_credentials,
)
from app.models.marketplace import SkillCredentialBinding
from app.models.skill import AgentSkillLink
from tests.authz.e01_support import add_skill
from tests.authz.f05_support import CALLER, OWNER, identity, secret
from tests.rooms.room_execution_fixture import seed_unit_room_execution


async def skill_runtime(
    db: AsyncSession, tmp_path: Path, *, skill_owner: UUID
) -> tuple[AgentConfig, RuntimeAccessPlan, SkillToolContext, AgentSkillLink]:
    fixture = await seed_unit_room_execution(db)
    await db.commit()
    context = await room_context_for_run(db, fixture.run.id, actor=fixture.actor)
    assert context is not None
    agent = fixture.agent
    skill = await add_skill(db, owner=skill_owner, slug="room-skill")
    link = AgentSkillLink(agent_id=agent.id, skill_id=skill.id, skill=skill)
    db.add(link)
    await db.commit()
    subject = subject_for_agent(agent, context, identity(agent))
    plan = RuntimeAccessPlan(agent, subject, (), (), (link,), ())
    descriptor = SkillRuntimeDescriptor(skill.id, skill.slug, skill.name, "", tmp_path, tmp_path)
    ctx = SkillToolContext(
        str(context.conversation_id),
        tmp_path,
        tmp_path,
        {skill.slug: descriptor},
        tenant_id=context.tenant_id,
    )
    cfg = AgentConfig(
        provider="e2e_scripted",
        model_name="test",
        api_key=None,
        base_url=None,
        system_prompt="",
        tools_config=[],
        thread_id=ctx.thread_id,
        org_context=context,
        agent_id=str(agent.id),
        user_id=str(CALLER),
        credential_subject_user_id=str(subject.account_user_id),
        agent_skills=[{"id": str(skill.id), "slug": skill.slug}],
        access_plan=plan,
    )
    return cfg, plan, ctx, link


async def test_shared_skill_never_inherits_another_accounts_credential(
    db: AsyncSession, tmp_path: Path
) -> None:
    cfg, plan, ctx, link = await skill_runtime(db, tmp_path, skill_owner=OWNER)
    skill_id = link.skill_id
    await resolve_runtime_credentials(ctx, db=db, cfg=cfg)
    assert cfg.room_skill_connections == ()
    await recheck_skill_connections(db, plan, (skill_id,), ())

    owner_key = await secret(db, OWNER, "demo-owner")
    link.skill.credential_requirements = [{"key": "api", "definition_key": "http_bearer"}]
    db.add(
        SkillCredentialBinding(
            skill_id=skill_id,
            user_id=OWNER,
            requirement_key="api",
            scope="skill",
            credential_id=owner_key.id,
        )
    )
    await db.commit()
    with pytest.raises(AppError, match="missing required credential") as missing:
        await resolve_runtime_credentials(ctx, db=db, cfg=cfg)
    assert missing.value.code == "MARKETPLACE_CREDENTIAL_REQUIRED"
    assert not cfg.room_skill_connections

    link.config = {"credential_bindings": {"api": str(owner_key.id)}}
    await db.commit()
    with pytest.raises(AppError, match="missing required credential"):
        await resolve_runtime_credentials(ctx, db=db, cfg=cfg)

    caller_key = await secret(db, CALLER, "demo-caller")
    link.config = {"credential_bindings": {"api": str(caller_key.id)}}
    await db.commit()
    await resolve_runtime_credentials(ctx, db=db, cfg=cfg)
    assert cfg.room_skill_connections == (
        RoomSkillConnection(skill_id, "api", caller_key.id, caller_key.updated_at.isoformat()),
    )
    assert (
        ctx.descriptors["room-skill"].credential_bindings["api"].decrypted["token"] == "demo-caller"
    )


async def test_room_rechecks_binding_and_link_without_opening_values(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, plan, ctx, link = await skill_runtime(db, tmp_path, skill_owner=CALLER)
    skill_id = link.skill_id
    first = await secret(db, CALLER, "demo-first")
    second = await secret(db, CALLER, "demo-second")
    link.skill.credential_requirements = [{"key": "api", "definition_key": "http_bearer"}]
    binding = SkillCredentialBinding(
        skill_id=skill_id,
        user_id=CALLER,
        requirement_key="api",
        scope="skill",
        credential_id=first.id,
    )
    db.add(binding)
    await db.commit()
    await resolve_runtime_credentials(ctx, db=db, cfg=cfg)
    pins = cfg.room_skill_connections
    assert pins == (RoomSkillConnection(skill_id, "api", first.id, first.updated_at.isoformat()),)

    unopened = AsyncMock(side_effect=AssertionError("dispatch must only read metadata"))
    monkeypatch.setattr("app.marketplace.credential_requirements.open_values", unopened)
    await recheck_skill_connections(db, plan, (skill_id,), pins)
    await tenant_encryption.seal(first, {"token": "demo-rotated"}, db=db)
    await db.commit()
    with pytest.raises(AppError) as rotated:
        await recheck_skill_connections(db, plan, (skill_id,), pins)
    assert rotated.value.code == "ROOM_NOT_FOUND"

    fresh = (RoomSkillConnection(skill_id, "api", first.id, first.updated_at.isoformat()),)
    await recheck_skill_connections(db, plan, (skill_id,), fresh)
    first.status = "revoked"
    await db.commit()
    with pytest.raises(AppError) as revoked:
        await recheck_skill_connections(db, plan, (skill_id,), fresh)
    assert revoked.value.code == "ROOM_NOT_FOUND"

    first.status = "active"
    binding.credential_id = second.id
    await db.commit()
    with pytest.raises(AppError) as rebound:
        await recheck_skill_connections(db, plan, (skill_id,), pins)
    assert rebound.value.code == "ROOM_NOT_FOUND"

    with pytest.raises(AppError) as unshared:
        await recheck_skill_connections(db, replace(plan, skill_links=()), (skill_id,), pins)
    assert unshared.value.status == 404
    link.link_status = "broken"
    await db.commit()
    with pytest.raises(AppError) as detached:
        await recheck_skill_connections(db, plan, (skill_id,), ())
    assert detached.value.status == 404
    unopened.assert_not_awaited()
