from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunIdentity, AgentRunSource, make_agent_runtime_name
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.prepared_run_input_builder import PreparedChildSource
from app.agent_runtime.prepared_run_support import unbound_lease
from app.agent_runtime.room_actor_policy import RoomActorPolicy
from app.agent_runtime.room_credentials import (
    prepared_actor_policies,
    prepared_room_actor_policy,
    room_actor_digests,
    room_actor_policy,
)
from app.agent_runtime.room_resource_connections import RoomToolConnection
from app.agent_runtime.runtime_config import AgentConfig, PreparedRunBinding
from app.authz.room_execution_scope import room_context_for_run
from app.exceptions import AppError
from tests.rooms.room_execution_fixture import seed_unit_room_execution


def test_prepared_actor_keeps_legacy_digest_and_binds_activated_tool_policy() -> None:
    actor_id, owner_id, tool_id = UUID(int=1), UUID(int=2), UUID(int=3)
    identity = AgentRunIdentity(
        actor_id, owner_id, owner_id, owner_id, "fixed", "agent_00000000", AgentRunSource.CHAT
    )
    tool = RoomToolConnection(tool_id, None)
    policy = RoomActorPolicy(identity, (), (tool,), (), ())
    legacy = room_actor_digests({"root": policy})["room_actor:root"]
    assert legacy == "5de897b2838f3502e56f43fad67a21b1246efff245155130ce456072ceb8cf9c"
    digests = {legacy}
    for kind in ("clock_policy_digest", "news_policy_digest"):
        for current in ("1" * 64, "2" * 64):
            checked = replace(policy, tools=(replace(tool, **{kind: current}),))
            digests.add(room_actor_digests({"root": checked})["room_actor:root"])
    assert len(digests) == 5


async def test_prepared_children_recheck_their_own_connection_and_implicit_child_uses_root(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    ctx = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    cfg = AgentConfig(
        provider="openai",
        model_name="fixture",
        model_id=str(rows.agent.model_id),
        org_context=ctx,
        user_id=str(ctx.user_id),
        caller_user_id=str(ctx.user_id),
        agent_id=str(ctx.agent_id),
        agent_owner_user_id=str(ctx.agent_owner_user_id),
        credential_subject_user_id=str(ctx.credential_subject_user_id),
        identity_mode="fixed",
        agent_runtime_name=make_agent_runtime_name(ctx.agent_id),
        thread_id=str(ctx.conversation_id),
        api_key="fixture-private-connection",
        resolved_model_credential_id=str(uuid4()),
        base_url=None,
        tools_config=[],
        system_prompt="fixture",
    )
    child_id = uuid4()
    child_name = make_agent_runtime_name(child_id)
    child_cfg = replace(
        cfg,
        agent_id=str(child_id),
        agent_runtime_name=child_name,
        identity_mode="per_user",
        credential_subject_user_id=str(ctx.user_id),
        resolved_model_credential_id=str(uuid4()),
    )
    child = PreparedChildSource(
        child_name,
        "fixture",
        "",
        "",
        LeaseModelSpec("openai", "fixture", "private"),
        agent_id=child_id,
        room_actor_policy=room_actor_policy(child_cfg),
    )
    actors = prepared_actor_policies(cfg, (child,))
    child_path = f"root/{child_name}"
    descriptors = {
        "provider:root:primary:openai:fixture": "root",
        f"provider:{child_path}:primary:openai:fixture": child_path,
        "tool:root/general-purpose:generated:ls": "root",
        f"child_launch:{child_path}": child_path,
    }
    binding = PreparedRunBinding(
        ctx.tenant_id,
        ctx.org_id,
        ctx.user_id,
        ctx.agent_id,
        ctx.conversation_id,
        rows.run.id,
        cfg.thread_id,
        ("root", "root/general-purpose", child_path),
        room_context=ctx,
    )
    lease = replace(
        unbound_lease(binding), descriptor_ids=frozenset(descriptors), room_actor_policies=actors
    )
    for descriptor, path in descriptors.items():
        policy = prepared_room_actor_policy(
            lease, kind=descriptor.partition(":")[0], descriptor_id=descriptor
        )
        assert policy is actors[path]
        assert policy.identity.caller_user_id == ctx.user_id
    assert actors["root"].identity.source == "chat"
    assert actors[child_path].identity.source == "subagent"
    assert actors["root"].models[0].credential_id != actors[child_path].models[0].credential_id
    broken = replace(lease, room_actor_policies={"root": actors["root"]})
    with pytest.raises(AppError):
        prepared_room_actor_policy(
            broken, kind="child_launch", descriptor_id=f"child_launch:{child_path}"
        )
    with pytest.raises(AppError):
        room_actor_policy(replace(child_cfg, caller_user_id=str(uuid4())))
    assert "fixture-private-connection" not in repr(actors)
    assert room_actor_digests(actors) != room_actor_digests(
        {
            **actors,
            child_path: room_actor_policy(
                replace(child_cfg, resolved_model_credential_id=str(uuid4()))
            ),
        }
    )
    assert not room_actor_digests(prepared_actor_policies(replace(cfg, org_context=rows.actor), ()))


async def test_frozen_policy_checks_actual_config_after_the_model_connection_is_revoked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
    from app.agent_runtime.room_credentials import recheck_room_actor
    from app.dependencies import CurrentUser
    from app.models.agent_lifecycle import ConversationRunAgent
    from app.services.conversation_agent_context import resolve_agent_context
    from app.tenancy.attribution import attribute_run
    from tests.authz.f05_support import secret
    from tests.conftest import TestSession

    rows = await seed_unit_room_execution(db)
    account = rows.actor.user_id
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        resolve_llm_api_key_for_agent,
    )
    captured = await secret(db, account, "local-test-key", "openai")
    rows.agent.llm_credential_id = captured.id
    attribution = attribute_run("chat", rows.actor, rows.agent)
    db.add(
        ConversationRunAgent(
            run_id=rows.run.id,
            agent_id=rows.agent.id,
            agent_id_snapshot=rows.agent.id,
            role="root",
            path=[],
            identity_mode_at_accept=rows.agent.identity_mode,
            **attribution.participant_columns(),
        )
    )
    await db.commit()
    ctx = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    cfg = await resolve_agent_context(
        db,
        ctx.conversation_id,
        CurrentUser(account, "fixture@example.test", "Fixture"),
        context=ctx,
        include_subagents=False,
    )
    policy = room_actor_policy(cfg)
    assert policy.models[0].credential_id == captured.id
    async with TestSession() as reader:
        await recheck_room_actor(reader, ctx, policy)
    captured.status = "disabled"
    await db.commit()
    async with TestSession() as reader:
        with pytest.raises(AppError) as rejected:
            await recheck_room_actor(reader, ctx, policy)
    assert rejected.value.status == 404
