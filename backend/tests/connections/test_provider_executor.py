from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain_core.messages.tool import ToolCall
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.authz.connection_pins import pinned_profiles, remember_profiles
from app.connections import registry
from app.connections.contracts import ProviderTool
from app.models.connection_profile import ConnectionProfile
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.tool_gateway.approval_targets import Subject, current_target
from app.tool_gateway.contracts import PreparedCall, ToolCallContext
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.names import with_key
from app.tools.keys import ref_of
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, seed_agent
from tests.connections.fakes import DelegatedProvider
from tests.sqlite_test_engine import TestSession

KEY = "provider:demo:calendar:create"
SCOPE = unit_context(TEST_USER_ID)


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> Iterator[DelegatedProvider]:
    provider = DelegatedProvider()
    registry.register(provider)
    monkeypatch.setattr("app.database.async_session", TestSession)
    try:
        yield provider
    finally:
        registry.unregister(provider.key)


async def _enabled(db: AsyncSession, enabled: bool) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**(tenant.settings or {}), "connection_providers": {"demo": enabled}}
    await db.commit()


def _profile(*, default: bool = True, label: str = "내 일정") -> ConnectionProfile:
    return ConnectionProfile(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=TEST_USER_ID,
        definition_key="calendar",
        provider_key="demo",
        label=label,
        status="active",
        external_account_ref=f"reference-{uuid4()}",
        is_default=default,
    )


async def _seed(db: AsyncSession, *, enabled: bool = True) -> tuple[ConnectionProfile, UUID]:
    _, _, agent = await seed_agent(db)
    first = _profile()
    db.add(first)
    await _enabled(db, enabled)
    return first, agent.id


async def _catalog(db: AsyncSession, agent_id: UUID) -> list[dict[str, Any]]:
    from app.tool_gateway.provider_catalog import provider_configs

    return await provider_configs(db, SCOPE, agent_id, "company-chat")


def _call(tool: GatewayTool, args: dict[str, Any] | None = None) -> ToolCall:
    return {"name": tool.name, "type": "tool_call", "id": "calendar-1", "args": args or {}}


async def test_company_opt_in_and_current_tool_policy_precede_execution(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    from app.services import tool_policies_admin as admin

    profile, agent_id = await _seed(db, enabled=False)
    assert not await _catalog(db, agent_id)
    await _enabled(db, True)
    (config,) = await _catalog(db, agent_id)
    assert config["resource_key"] == KEY and config["profile_id"] == str(profile.id)
    assert profile.external_account_ref and profile.external_account_ref not in repr(config)
    tool = create_tool_for_runtime(config)
    assert isinstance(tool, GatewayTool)
    assert tool.name == with_key("create", "provider", KEY)
    assert ref_of(tool).key == KEY
    assert tool.metadata and tool.metadata["server_name"] == "demo"
    assert "calendar" in tool.metadata["search_text"]
    target = await admin._target(db, TEST_TENANT_ID, KEY)
    assert target.kind == "provider" and target.effective_tier == 2
    assert any(row.key == KEY for row in await admin._targets(db, TEST_TENANT_ID))
    await _enabled(db, False)
    blocked = await tool.ainvoke(_call(tool))
    assert blocked.status == "error" and not adapter.calls
    await _enabled(db, True)
    db.add(ResourcePolicy(tenant_id=TEST_TENANT_ID, resource_key=KEY, enabled=False))
    await db.commit()
    assert not await _catalog(db, agent_id)
    blocked = await tool.ainvoke(_call(tool))
    assert blocked.status == "error" and not adapter.calls


async def test_a_stored_call_never_moves_from_a_revoked_account_to_a_new_default(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    adapter.tools = (replace(adapter.tools[0], read_only=True),)
    original, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    old_tool = create_tool_for_runtime(config)
    assert isinstance(old_tool, GatewayTool)
    original.status, original.is_default = "revoked", False
    await db.commit()
    assert not await _catalog(db, agent_id)
    replacement = _profile(label="새 일정")
    db.add(replacement)
    await db.commit()
    (fresh,) = await _catalog(db, agent_id)
    assert fresh["profile_id"] == str(replacement.id)
    denied = await old_tool.ainvoke(_call(old_tool))
    assert denied.status == "error" and not adapter.calls
    current = create_tool_for_runtime(fresh)
    assert isinstance(current, GatewayTool)
    assert (await current.ainvoke(_call(current))).status == "success"
    assert adapter.calls


async def test_connection_choice_is_outside_the_model_and_never_falls_back(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    from app.agent_runtime.runtime.connection_guard import ConnectionGuardMiddleware
    from app.agent_runtime.runtime.connection_guard_policy import build_connection_guard_policy
    from app.agent_runtime.runtime_config import AgentConfig
    from app.credentials.connection_requirements import from_guard_item

    first, agent_id = await _seed(db)
    second = _profile(label="다른 일정", default=False)
    db.add(second)
    first.is_default = False
    await db.commit()
    (missing,) = await _catalog(db, agent_id)
    assert not missing.get("profile_id")
    tool = create_tool_for_runtime(missing)
    assert isinstance(tool, GatewayTool)
    assert "profile_id" not in str(tool.args)
    cfg = AgentConfig(
        thread_id="fixture",
        provider="openai",
        model_name="fixture",
        api_key=None,
        base_url=None,
        system_prompt="",
        user_id=str(TEST_USER_ID),
        org_context=SCOPE,
        tools_config=[missing],
    )
    policy = build_connection_guard_policy(cfg, [tool], mode="interrupt")
    guard = ConnectionGuardMiddleware(policy)
    ((_, reason, item),) = await guard._problems([_call(tool)])
    req = from_guard_item(item, requester_user_id=TEST_USER_ID, reason=reason)
    assert req["resource"]["type"] == "provider" and req["resource"]["id"] == KEY
    assert req["connect"]["provider_key"] == "demo"
    assert req["connect"]["definition_key"] == "calendar"
    assert req["connect"]["kind"] == "binding" and req["fixable_by"] == "me"
    result = await tool.ainvoke(_call(tool, {"profile_id": str(second.id)}))
    assert result.status == "error" and not adapter.calls
    second.is_default = True
    await db.commit()
    (selected,) = await _catalog(db, agent_id)
    assert selected["profile_id"] == str(second.id)
    run = ConversationRun()
    remember_profiles(run, [selected])
    second.is_default = False
    await db.flush()
    first.is_default = True
    await db.commit()
    with pinned_profiles(run.metadata_json):
        (resumed,) = await _catalog(db, agent_id)
        assert resumed["profile_id"] == str(second.id)
        second.status = "revoked"
        await db.commit()
        assert not await _catalog(db, agent_id)
    (fresh,) = await _catalog(db, agent_id)
    assert fresh["profile_id"] == str(first.id)


async def test_approval_tracks_the_selected_account_and_the_visible_definition(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    profile, _ = await _seed(db)
    second = _profile(default=False, label="회의 일정")
    db.add(second)
    await db.commit()
    subject = Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    chosen, policy = await current_target(db, subject, KEY, {}, profile_id=str(second.id))
    assert policy and chosen.risk_tier == 2
    assert chosen.connection_ref == str(second.id) and chosen.account_label == second.label
    assert chosen.tool_label == next(tool.name for tool in adapter.tools if tool.key == "create")
    assert chosen.connection_revision and chosen.definition_fingerprint
    assert second.external_account_ref and second.external_account_ref not in repr(chosen)
    current, _ = await current_target(db, subject, KEY, {})
    assert current.connection_ref == str(profile.id)
    assert current.identity() != chosen.identity()
    other, _ = await current_target(
        db, replace(subject, user_id=uuid4()), KEY, {}, profile_id=str(second.id)
    )
    assert not other.account_label and not other.connection_ref


async def test_provider_registry_key_is_bounded_as_a_whole() -> None:
    from app.tools.keys import provider_key

    adapter = DelegatedProvider("demo")
    prefix = "provider:demo:calendar:"
    item = "a" * (120 - len(prefix))
    adapter.tools = (ProviderTool(item, "A", "read", {}, True),)
    registry.register(adapter)
    try:
        assert provider_key("demo", "calendar", item) == prefix + item
    finally:
        registry.unregister("demo")
    adapter.tools = (replace(adapter.tools[0], key=item + "a"),)
    with pytest.raises(ValueError, match="120"):
        registry.register(adapter)
    with pytest.raises(ValueError, match="120"):
        provider_key("demo", "calendar", "bad:key")


async def test_access_to_a_read_tool_uses_only_the_callers_profile(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    adapter.tools = (replace(adapter.tools[0], read_only=True),)
    profile, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    tool = create_tool_for_runtime(config)
    assert isinstance(tool, GatewayTool)
    result = await tool.ainvoke(_call(tool))
    assert result.status == "success" and adapter.calls
    assert profile.external_account_ref and profile.external_account_ref not in repr(adapter.calls)
    assert str(TEST_USER_ID) not in repr(adapter.calls)
    adapter.calls.clear()
    profile.status = "revoked"
    await db.commit()
    denied = await tool.ainvoke(_call(tool))
    assert denied.status == "error" and not adapter.calls


async def test_unconfirmed_writes_are_not_retried(
    db: AsyncSession, adapter: DelegatedProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.tool_gateway.executors.provider import provider_executor

    _, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    executor = provider_executor(config)
    ctx = ToolCallContext.from_config(config)
    call = PreparedCall(executor.tool, "create-once", {})
    sent: list[str] = []

    async def lost(*_args: Any, idempotency_key: str) -> Any:
        sent.append(idempotency_key)
        raise TimeoutError

    monkeypatch.setattr(adapter, "invoke", lost)
    result = await executor.invoke(ctx, call, None, deadline=asyncio.get_running_loop().time() + 30)
    assert result.outcome == "unknown" and result.may_have_run
    assert len(sent) == 1 and sent[0] != call.call_id


async def test_new_provider_appears_only_in_the_callers_chat_and_prepared_tools(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    from app.agent_runtime.identity import AgentRunSource, resolve_agent_run_identity
    from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
    from app.services.chat.runtime_context import build_tools_config, get_agent_with_tools
    from app.tools.keys import ref_from_config

    profile, agent_id = await _seed(db)
    agent = await get_agent_with_tools(db, agent_id, SCOPE)
    assert agent
    identity = resolve_agent_run_identity(
        agent_id=agent_id,
        agent_owner_user_id=TEST_USER_ID,
        caller_user_id=TEST_USER_ID,
        runtime_name=agent.runtime_name,
        identity_mode=agent.identity_mode,
        source=AgentRunSource.CHAT,
    )
    configs = await build_tools_config(
        agent,
        context=SCOPE,
        db=db,
        conversation_id="chat",
        identity=identity,
    )
    (cfg,) = configs
    assert ref_from_config(cfg, name=cfg["name"]).key == KEY
    selected = prepared_tool_set(
        configs,
        create_tool=create_tool_for_runtime,
        allow_mcp=True,
        stored_policy=True,
    )
    assert cfg["call_name"] in selected.names
    assert any(origin.key == KEY for origin in selected.origins)
    assert f"profile:{profile.id}" in selected.secret_reference_ids
    assert not await build_tools_config(
        agent,
        context=SCOPE,
        db=db,
        identity=identity,
        read_only=True,
    )
    child = replace(identity, source=AgentRunSource.SUBAGENT)
    assert not await build_tools_config(agent, context=SCOPE, db=db, identity=child)


async def test_admin_can_save_a_bounded_provider_key_and_hide_a_single_action(
    db: AsyncSession,
    adapter: DelegatedProvider,
    test_app: FastAPI,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import audit_service
    from tests.authz.d04_support import seed_scope
    from tests.authz.e09_support import MEMBER, TENANT, acting_as, make_admin

    monkeypatch.setattr(audit_service, "async_session", TestSession)
    await seed_scope(db)
    await make_admin(db)
    await _enabled(db, True)
    key = "provider:demo:calendar:"
    tool = "a" * (120 - len(key))
    key += tool
    monkeypatch.setattr(
        adapter,
        "tools",
        (*adapter.tools, ProviderTool(tool, "일정 삭제", "일정을 삭제합니다.", {})),
    )
    base = f"{TENANT}/guardrails/tool-policies"
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        choices = await client.get(f"{base}/targets")
        assert choices.status_code == 200, choices.text
        by_key = {item["key"]: item for item in choices.json()}
        assert by_key[key]["kind"] == "provider" and not by_key[key]["tier_editable"]
        assert by_key[key]["effective_tier"] == 3
        assert by_key[KEY]["effective_tier"] == 2

        async def version() -> dict[str, str]:
            response = await client.get(base)
            assert response.status_code == 200, response.text
            return {"If-Match": response.headers["etag"]}

        saved = await client.put(f"{base}/{key}", json={"enabled": False}, headers=await version())
        assert saved.status_code == 200, saved.text
        assert saved.json()["policy"]["resource_key"] == key
        over = await client.put(f"{base}/{key}x", json={"enabled": False}, headers=await version())
        assert over.status_code == 422 and "120" in over.text
        await _enabled(db, False)
        off = await client.get(f"{base}/targets")
        assert not any(item["key"] == key for item in off.json())


async def test_stale_definition_or_account_is_never_called(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    adapter.tools = (replace(adapter.tools[0], read_only=True),)
    profile, agent_id = await _seed(db)
    (cfg,) = await _catalog(db, agent_id)
    tool = create_tool_for_runtime(cfg)
    assert isinstance(tool, GatewayTool)
    supplied = await tool.ainvoke(_call(tool, {"profile_id": str(uuid4())}))
    assert supplied.status == "error" and not adapter.calls
    original = adapter.tools
    adapter.tools = (replace(original[0], description="다른 작업"),)
    assert create_tool_for_runtime(cfg) is None
    changed = await tool.ainvoke(_call(tool))
    assert changed.status == "error" and not adapter.calls
    adapter.tools = original
    profile.external_account_ref = "new-account"
    await db.commit()
    current, _ = await current_target(
        db, Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID), KEY, {}, profile_id=str(profile.id)
    )
    assert current.connection_changed(ToolCallContext.from_config(cfg))
    changed = await tool.ainvoke(_call(tool))
    assert changed.status == "error" and not adapter.calls


async def test_lost_result_recovered_by_the_service_uses_the_same_opaque_key(
    db: AsyncSession, adapter: DelegatedProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.connections.contracts import Profile
    from app.tool_gateway.executors.provider import provider_executor

    _, agent_id = await _seed(db)
    (cfg,) = await _catalog(db, agent_id)
    executor = provider_executor(cfg)
    ctx = ToolCallContext.from_config(cfg)
    call = PreparedCall(executor.tool, "remember", {})

    async def sent(
        profile: Profile, tool: ProviderTool, arguments: dict[str, Any], *, idempotency_key: str
    ) -> Any:
        assert profile.external_account_ref
        adapter.calls.append(idempotency_key)
        raise TimeoutError

    monkeypatch.setattr(adapter, "invoke", sent)
    result = await executor.invoke(ctx, call, None, deadline=asyncio.get_running_loop().time() + 30)
    assert result.outcome == "success" and result.content == {"created": True}
    (key,) = adapter.calls
    assert str(TEST_USER_ID) not in key and call.call_id not in key


async def test_approval_uses_the_pinned_local_binding_and_its_own_label(
    db: AsyncSession,
) -> None:
    from app.models.resource_credential_binding import ResourceCredentialBinding
    from tests.authz.d04_support import add_tool, seed_scope
    from tests.authz.e01_support import add_credential

    await seed_scope(db)
    tool = await add_tool(db)
    tool.credential_mode = "per_user"
    tool.credential_definition_key = "http_bearer"
    scope = Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    key = f"tool:{tool.id}"

    async def account(label: str, *, default: bool) -> ConnectionProfile:
        credential = await add_credential(db)
        profile = ConnectionProfile(
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            provider_key="moldy",
            definition_key="http_bearer",
            credential_id=credential.id,
            label=label,
            status="active",
        )
        db.add(profile)
        await db.flush()
        db.add(
            ResourceCredentialBinding(
                user_id=TEST_USER_ID,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                resource_type="tool",
                resource_id=tool.id,
                credential_id=credential.id,
                profile_id=profile.id,
                is_default=default,
            )
        )
        await db.commit()
        return profile

    first = await account("개인 연결", default=True)
    second = await account("별도 연결", default=False)
    latest, _ = await current_target(db, scope, key, {})
    pinned, _ = await current_target(db, scope, key, {}, profile_id=str(second.id))
    absent, _ = await current_target(db, scope, key, {}, profile_id=str(uuid4()))
    assert latest.account_label == first.label and latest.connection_ref == str(first.id)
    assert pinned.account_label == second.label and pinned.connection_ref == str(second.id)
    assert latest.connection_revision != pinned.connection_revision
    assert not absent.account_label and not absent.connection_ref


async def test_default_or_label_change_preserves_identity_but_reauthorization_invalidates_it(
    db: AsyncSession,
    adapter: DelegatedProvider,
) -> None:
    first, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    scope = Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    ctx = ToolCallContext.from_config(config)
    run = ConversationRun()
    remember_profiles(run, [config])
    first.is_default = False
    first.label = "이름만 변경"
    first.revision += 1
    await db.flush()
    db.add(_profile(label="새 기본값"))
    await db.commit()
    with pinned_profiles(run.metadata_json):
        (resumed,) = await _catalog(db, agent_id)
        current, policy = await current_target(db, scope, KEY, {}, profile_id=resumed["profile_id"])
        assert policy and current.account_label == first.label
        assert not current.connection_changed(ctx)
        first.credential_revision += 1
        await db.commit()
        updated, _ = await current_target(db, scope, KEY, {}, profile_id=resumed["profile_id"])
        assert updated.connection_changed(ctx)


async def test_account_problem_is_visible_only_to_its_owner(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    from app.agent_runtime.runtime.connection_guard import ConnectionGuardMiddleware
    from app.agent_runtime.runtime.connection_guard_policy import build_connection_guard_policy
    from app.agent_runtime.runtime_config import AgentConfig
    from app.credentials.connection_requirements import from_guard_item, to_public

    first, agent_id = await _seed(db)
    first.status = "auth_needed"
    await db.commit()
    (config,) = await _catalog(db, agent_id)
    tool = create_tool_for_runtime(config)
    assert isinstance(tool, GatewayTool)
    cfg = AgentConfig(
        thread_id="fixture",
        provider="openai",
        model_name="fixture",
        api_key=None,
        base_url=None,
        system_prompt="",
        user_id=str(TEST_USER_ID),
        org_context=SCOPE,
        tools_config=[config],
    )
    guard = ConnectionGuardMiddleware(build_connection_guard_policy(cfg, [tool], mode="interrupt"))
    ((_, reason, item),) = await guard._problems([_call(tool)])
    req = from_guard_item(item, requester_user_id=TEST_USER_ID, reason=reason)
    mine = to_public(req, viewer_user_id=TEST_USER_ID, can_view_config=False)
    other = to_public(req, viewer_user_id=uuid4(), can_view_config=False)
    assert mine["reason"] == "expired" and mine["connect"]["profile_id"] == str(first.id)
    assert other["fixable_by"] == "owner" and str(first.id) not in repr(other)
    assert "provider_key" not in other["connect"] and KEY not in repr(other)
    assert not adapter.calls


async def test_a_reconnect_between_catalog_check_and_delivery_stops_the_call(
    db: AsyncSession,
    adapter: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.connections import service

    adapter.tools = (replace(adapter.tools[0], read_only=True),)
    profile, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    tool = create_tool_for_runtime(config)
    assert isinstance(tool, GatewayTool)
    read = service.list_provider_tools

    async def reconnect(
        session: AsyncSession, *args: Any, **kwargs: Any
    ) -> tuple[ProviderTool, ...]:
        actions = await read(session, *args, **kwargs)
        current = await session.get_one(ConnectionProfile, profile.id)
        current.credential_revision += 1
        await session.flush()
        return actions

    monkeypatch.setattr(service, "list_provider_tools", reconnect)
    message = await tool.ainvoke(_call(tool))
    assert message.status == "error" and not adapter.calls


@pytest.mark.parametrize("lost", [False, True])
async def test_an_approved_provider_write_records_the_outcome_and_cannot_be_sent_twice(
    db: AsyncSession,
    adapter: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
    lost: bool,
) -> None:
    from app.approvals import recording, service
    from app.chat_recovery.receipts import ToolRecoveryBlocked
    from app.models.approval_grant import ApprovalGrant
    from app.models.conversation_run import ConversationRunToolReceipt
    from app.tool_gateway.executors.provider import provider_executor
    from app.tool_gateway.gateway import Gateway
    from app.tool_gateway.provider_catalog import provider_configs
    from tests.authz.g03_support import seed_conversation
    from tests.test_approval_requests import _interrupted_run, _record

    conversation = await seed_conversation(db)
    original = await _interrupted_run(db, conversation)
    original.run_source = "CHAT"
    profile = _profile()
    db.add(profile)
    await _enabled(db, True)
    assert original.agent_id
    (cfg,) = await provider_configs(db, SCOPE, original.agent_id, str(conversation.id))
    executor = provider_executor(cfg)
    definition = executor.tool
    call = PreparedCall(definition, "calendar-entry", {})
    scope = Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    target, policy = await current_target(
        db,
        scope,
        KEY,
        call.arguments,
        profile_id=cfg["profile_id"],
        definition=definition.definition_fingerprint,
        destination=definition.destination_fingerprint,
    )
    assert policy and policy.requires_approval
    card = service.PendingInterrupt(
        "request",
        {
            "action_requests": [
                {
                    "name": definition.call_name,
                    "tool_call_id": call.call_id,
                    "args": {},
                }
            ],
            "review_configs": [
                {
                    "action_name": definition.call_name,
                    "allowed_decisions": ["approve", "reject"],
                    "approval_target": target.identity(),
                }
            ],
        },
    )
    await _record(db, original, card)
    resumed = ConversationRun(
        conversation_id=original.conversation_id,
        agent_id=original.agent_id,
        user_id=original.user_id,
        org_id=original.org_id,
        tenant_id=original.tenant_id,
        source="resume",
        run_source="CHAT",
        parent_run_id=original.id,
        status="running",
        owner_generation=1,
        is_active=True,
    )
    db.add(resumed)
    await db.flush()
    await recording.claim_resume(
        db,
        parent_run_id=original.id,
        actor_id=original.user_id,
        responses={"request": {"decisions": [{"type": "approve"}]}},
        resumed_run_id=resumed.id,
    )
    await db.commit()
    ctx = replace(ToolCallContext.from_config(cfg), run_id=str(resumed.id))
    gateway = Gateway(executor, timeout_seconds=30)
    if lost:

        async def unanswered(*args: Any, idempotency_key: str, **kwargs: Any) -> Any:
            adapter.calls.append(idempotency_key)
            raise TimeoutError

        monkeypatch.setattr(adapter, "invoke", unanswered)
        monkeypatch.setattr(
            adapter,
            "capabilities",
            frozenset(name for name in adapter.capabilities if name != "execution_lookup"),
        )
        with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
            await gateway.execute(ctx, call)
    else:
        result = await gateway.execute(ctx, call)
        assert result.outcome == "success"
    assert (await gateway.execute(ctx, call)).outcome == "refused"
    (sent,) = adapter.calls
    assert sent and sent != call.call_id
    receipt = await db.get_one(ConversationRunToolReceipt, (resumed.id, call.call_id))
    assert receipt.outcome == ("unknown" if lost else "success")
    assert receipt.resource_key == KEY
    assert receipt.approval_grant_id
    grant = await db.get_one(ApprovalGrant, receipt.approval_grant_id)
    assert grant.status == "consumed" and grant.connection_ref == str(profile.id)


async def test_a_high_risk_name_or_an_account_selector_cannot_be_offered_as_a_safe_read(
    db: AsyncSession,
    adapter: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tool_gateway.contracts import NeedsApproval
    from app.tool_gateway.executors.provider import provider_executor
    from app.tool_gateway.gateway import Gateway

    _, agent_id = await _seed(db)
    monkeypatch.setattr(
        adapter,
        "tools",
        (
            ProviderTool("send_mail", "메일 발송", "메시지를 보냅니다.", {}, True),
            ProviderTool(
                "calendar_lookup",
                "일정 조회",
                "일정을 찾습니다.",
                {"type": "object", "properties": {"profile_id": {"type": "string"}}},
                True,
            ),
        ),
    )
    (config,) = await _catalog(db, agent_id)
    assert config["effective_tier"] == 3 and config["resource_key"].endswith(":send_mail")
    executor = provider_executor(config)
    gateway = Gateway(executor, timeout_seconds=30)
    prepared = await gateway.prepare(
        ToolCallContext.from_config(config), "a", executor.tool.call_name, {}
    )
    assert isinstance(prepared, NeedsApproval)
    assert not adapter.calls


async def test_explicit_profile_cannot_replace_a_profile_already_pinned_to_this_run(
    db: AsyncSession,
    adapter: DelegatedProvider,
) -> None:
    from app.tool_gateway.provider_catalog import selected_provider_profile

    first, agent_id = await _seed(db)
    second = _profile(label="다른 연결", default=False)
    db.add(second)
    await db.commit()
    run = ConversationRun()
    remember_profiles(run, await _catalog(db, agent_id))
    with pinned_profiles(run.metadata_json):
        pinned = await selected_provider_profile(db, SCOPE, KEY, None)
        assert pinned and pinned.id == first.id
        assert not await selected_provider_profile(db, SCOPE, KEY, str(second.id))


async def test_invalid_account_specific_catalog_does_not_expose_provider_details(
    db: AsyncSession,
    adapter: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.connections.contracts import Profile

    adapter.tools = (replace(adapter.tools[0], read_only=True),)
    _, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    tool = create_tool_for_runtime(config)
    assert isinstance(tool, GatewayTool)

    async def duplicates(profile: Profile) -> tuple[ProviderTool, ...]:
        return adapter.tools * 2

    monkeypatch.setattr(adapter, "list_tools", duplicates)
    response = await tool.ainvoke(_call(tool))
    assert response.status == "error" and not adapter.calls


async def test_search_uses_published_korean_text_without_presenting_account_metadata(
    db: AsyncSession, adapter: DelegatedProvider
) -> None:
    from types import SimpleNamespace

    from langchain_core.messages import HumanMessage
    from langchain_core.utils.function_calling import convert_to_openai_tool

    from app.tool_gateway.search import KoreanToolRetriever

    adapter.tools = (
        ProviderTool(
            "upcoming",
            "다음 일정",
            "다가오는 일정을 조회합니다.",
            {"type": "object"},
            True,
        ),
    )
    profile, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    selected = create_tool_for_runtime(config)
    assert isinstance(selected, GatewayTool)
    runtime = SimpleNamespace(state={"messages": [HumanMessage("다가오는 일정 확인")]})
    (match,) = KoreanToolRetriever().retrieve("일정", [selected], runtime)
    assert match.tool.name == with_key("upcoming", "provider", config["resource_key"])
    visible = repr(convert_to_openai_tool(match.tool))
    assert "다음 일정" in visible and "profile_id" not in visible
    assert profile.external_account_ref
    for private in (
        str(profile.id),
        str(TEST_USER_ID),
        profile.label,
        profile.external_account_ref,
    ):
        assert private not in visible


async def test_a_changed_provider_definition_needs_fresh_approval(
    db: AsyncSession,
    adapter: DelegatedProvider,
) -> None:
    from app.tools.tiers import current_approval

    adapter.tools = (ProviderTool("send", "연락", "메시지를 발송합니다.", {}),)
    _, agent_id = await _seed(db)
    (config,) = await _catalog(db, agent_id)
    key = config["resource_key"]
    db.add(
        ResourcePolicy(
            tenant_id=TEST_TENANT_ID,
            resource_key=key,
            allowed_modes=["never"],
            preapprove_tier3=True,
            preapproved_fingerprint=config["tool_fingerprint"],
        )
    )
    await db.commit()
    before = await current_approval(db, TEST_TENANT_ID, key)
    assert before and before.preapproved and not before.requires_approval
    adapter.tools = (replace(adapter.tools[0], description="다른 수신자에게 메시지를 발송합니다."),)
    after = await current_approval(db, TEST_TENANT_ID, key)
    assert after and not after.preapproved and after.requires_approval
    assert not adapter.calls
