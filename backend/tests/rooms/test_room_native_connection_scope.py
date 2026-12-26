"""Scope of the registered personal connection offered on a protected Room run."""

from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_news_access import (
    RoomNewsSelection,
    require_room_news_selection,
    room_news_headers,
)
from app.agent_runtime.room_news_connection import configure_room_news, selected_room_news
from app.agent_runtime.room_text_surface import configure_room_text
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_agent_checks import bind_request_authz, current_authz
from app.authz.org_context import OrgContext
from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.config import settings
from app.conversation_gate.decisions import GateReason
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.organization import Organization, OrganizationMember, TenantMember
from app.models.tool import AgentToolLink, Tool
from app.services import credential_binding_service
from app.services.conversation_agent_context import resolve_agent_context
from app.services.room_run_news_selection import bind_configured_room_news
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.e01_support import add_credential
from tests.authz.e07_support import foreign_tenant
from tests.authz.f05_support import bind, enforce
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_run_jobs import _pin_room_text


@pytest.fixture(autouse=True)
def _enable_room_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)


async def link_news_resource(db: AsyncSession, actor: OrgContext, agent: Agent) -> Tool:
    resource = Tool(
        name="naver_search_news",
        definition_key="naver_search_news",
        credential_mode="per_user",
        credential_definition_key="naver_search",
        user_id=actor.user_id,
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
    )
    db.add(resource)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=resource.id, delegated_by=actor.user_id))
    agent.middleware_configs = [
        {
            "type": "human_in_the_loop",
            "params": {
                "interrupt_on": {"naver_search_news": {"allowed_decisions": ["approve", "reject"]}}
            },
        }
    ]
    await db.flush()
    return resource


async def _linked_news(db: AsyncSession, rows: ExecutionRows) -> Tool:
    resource = await link_news_resource(db, rows.actor, rows.agent)
    status = rows.run.status
    await _pin_room_text(db, rows, "off")
    rows.run.status = status
    rows.run.metadata_json = {**(rows.run.metadata_json or {}), "room_control_version": 5}
    await db.flush()
    return resource


async def _configuration(db: AsyncSession, rows: ExecutionRows) -> AgentConfig:
    room = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, actor=rows.actor)
    user = CurrentUser(room.user_id, "requester@example.test", "Requester")
    cfg = await resolve_agent_context(
        db,
        room.conversation_id,
        user,
        context=room,
        room_text_policy=await read_room_publication_policy(db, room.tenant_id),
    )
    configure_room_text(cfg)
    await configure_room_news(db, cfg)
    return cfg


async def _personal_credential(db: AsyncSession, actor: OrgContext) -> Credential:
    return await credential_service.create(
        db,
        CredentialCreation("naver_search", "News", {"client_id": "unit", "client_secret": "dummy"}),
        actor,
    )


async def _allow_resource(rows: ExecutionRows, tool: Tool, credential: Credential) -> None:
    user = f"user:{rows.actor.user_id}"
    service = enforce(
        (user, "can_use", f"tool:{tool.id}"),
        (user, "can_use", f"credential:{credential.id}"),
        (user, "can_use", f"llm_model:{rows.agent.model_id}"),
        (user, "can_request", f"room:{rows.room.id}"),
        (user, "can_view", f"room:{rows.room.id}"),
        (user, "can_run", f"agent:{rows.agent.id}"),
    )
    await bind_request_authz(service)


async def _bind(db: AsyncSession, rows: ExecutionRows, tool: Tool) -> Credential:
    credential = await _personal_credential(db, rows.actor)
    await _allow_resource(rows, tool, credential)
    await credential_binding_service.bind(
        db,
        rows.actor,
        current_authz(),
        resource_type="tool",
        resource_id=tool.id,
        credential_id=credential.id,
    )
    await db.commit()
    return credential


async def _assert_no_decryption(db: AsyncSession, cfg: AgentConfig, pin: RoomNewsSelection) -> None:
    assert cfg.room_execution is not None and cfg.conversation_gate is not None
    with (
        patch("app.credentials.run_resolution.open_values", new_callable=AsyncMock) as decrypt,
        pytest.raises(AppError) as denied,
    ):
        await room_news_headers(
            db,
            cfg.room_execution,
            pin,
            query="Room reports",
            call_id="call_news",
            policy_digest=room_policy_semantic_digest(cfg.conversation_gate),
        )
    decrypt.assert_not_awaited()
    assert denied.value.code in {"ROOM_NOT_FOUND", GateReason.INVALID_ADMISSION.value}


@pytest.mark.parametrize("unavailable", ["fixed_identity", "shared_connection", "system_tool"])
async def test_news_cannot_offer_owner_shared_or_platform_authority(
    db: AsyncSession, unavailable: str
) -> None:
    rows = await seed_unit_room_execution(
        db, identity_mode="fixed" if unavailable == "fixed_identity" else "per_user"
    )
    resource = await _linked_news(db, rows)
    await _bind(db, rows, resource)
    if unavailable == "shared_connection":
        shared = await add_credential(db, owner=rows.actor.user_id, definition_key="naver_search")
        resource.credential_mode = "shared"
        resource.credential_id = shared.id
    elif unavailable == "system_tool":
        resource.is_system = True
        resource.user_id = resource.org_id = resource.tenant_id = None
    await db.flush()
    cfg = await _configuration(db, rows)
    assert not cfg.tools_config


async def test_only_the_registered_personal_news_tool_survives_room_text_selection(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    resource = await _linked_news(db, rows)
    credential = await _bind(db, rows, resource)
    cfg = await _configuration(db, rows)
    pin = RoomNewsSelection(resource.id, credential.id)
    assert selected_room_news(cfg.tools_config) == (pin.tool_id, pin.credential_id)
    assert cfg.room_execution is not None
    await require_room_news_selection(db, cfg.room_execution, pin, active=True)
    fence = claim_run_owner(rows.run, "native-news-worker")
    await db.commit()
    with run_fence_scope(fence):
        await _assert_no_decryption(db, cfg, pin)
    await bind_configured_room_news(db, rows.run, cfg.room_execution, pin)
    await db.commit()
    with run_fence_scope(fence):
        await _assert_no_decryption(db, cfg, pin)
    assert cfg.conversation_gate is not None
    cfg.conversation_gate = replace(cfg.conversation_gate, mode="enforce")
    configure_room_text(cfg)
    await configure_room_news(db, cfg)
    assert not cfg.tools_config


@pytest.mark.parametrize(
    "change", ["disconnect", "other_host", "renamed", "parameters", "disabled"]
)
async def test_changed_connection_or_tool_blocks_its_previously_captured_selection(
    db: AsyncSession, change: str
) -> None:
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    tool = await _linked_news(db, rows)
    credential = await _bind(db, rows, tool)
    cfg = await _configuration(db, rows)
    pin = selected_room_news(cfg.tools_config)
    assert pin is not None and cfg.room_execution is not None
    await bind_configured_room_news(db, rows.run, cfg.room_execution, pin)
    await db.commit()
    if change == "disconnect":
        await credential_binding_service.unbind(
            db, rows.actor, resource_type="tool", resource_id=tool.id
        )
    elif change == "other_host":
        credential.allowed_hosts = ["api.example.test"]
    elif change == "renamed":
        tool.name = "Another registered name"
    elif change == "parameters":
        tool.parameters = {"query": "preconfigured"}
    else:
        tool.enabled = False
    await db.commit()
    with pytest.raises(AppError) as denied:
        await require_room_news_selection(db, cfg.room_execution, pin, active=True)
    assert denied.value.status == 404
    await _assert_no_decryption(db, cfg, pin)
    assert not (await _configuration(db, rows)).tools_config


async def test_reconnecting_does_not_give_the_old_run_access_to_the_new_credential(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    tool = await _linked_news(db, rows)
    original = await _bind(db, rows, tool)
    cfg = await _configuration(db, rows)
    context = cfg.room_execution
    pin = selected_room_news(cfg.tools_config)
    assert context is not None and pin is not None
    assert pin == RoomNewsSelection(tool.id, original.id)
    await bind_configured_room_news(db, rows.run, context, pin)
    await db.commit()
    replacement = await _bind(db, rows, tool)
    assert replacement.id != original.id
    replacement_pin = RoomNewsSelection(tool.id, replacement.id)
    with pytest.raises(AppError) as denied:
        await require_room_news_selection(db, context, pin, active=True)
    assert denied.value.status == 404
    await require_room_news_selection(db, context, replacement_pin, active=True)
    for candidate in (pin, replacement_pin):
        await _assert_no_decryption(db, cfg, candidate)


async def test_another_members_connection_cannot_satisfy_an_unbound_requester(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    tool = await _linked_news(db, rows)
    other = replace(rows.actor, user_id=OTHER_USER_ID)
    credential = await _personal_credential(db, other)
    await bind(db, other.user_id, "tool", tool.id, credential)
    await _allow_resource(rows, tool, credential)
    cfg = await _configuration(db, rows)
    assert not cfg.tools_config and cfg.room_execution is not None
    with pytest.raises(AppError) as denied:
        await require_room_news_selection(
            db, cfg.room_execution, RoomNewsSelection(tool.id, credential.id), active=True
        )
    assert denied.value.status == 404
    await _assert_no_decryption(db, cfg, RoomNewsSelection(tool.id, credential.id))


async def test_same_requesters_credential_in_another_company_cannot_be_used(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    tool = await _linked_news(db, rows)
    tenant_id = await foreign_tenant(db)
    org = Organization(tenant_id=tenant_id, name="Another organization", slug="other-news")
    db.add(org)
    await db.flush()
    db.add_all(
        [
            TenantMember(tenant_id=tenant_id, user_id=rows.actor.user_id),
            OrganizationMember(org_id=org.id, tenant_id=tenant_id, user_id=rows.actor.user_id),
        ]
    )
    await db.flush()
    other_scope = replace(rows.actor, org_id=org.id, tenant_id=tenant_id)
    credential = await _personal_credential(db, other_scope)
    await bind(db, rows.actor.user_id, "tool", tool.id, credential)
    await _allow_resource(rows, tool, credential)
    cfg = await _configuration(db, rows)
    assert not cfg.tools_config and cfg.room_execution is not None
    with pytest.raises(AppError) as denied:
        await require_room_news_selection(
            db, cfg.room_execution, RoomNewsSelection(tool.id, credential.id), active=True
        )
    assert denied.value.status == 404
    await _assert_no_decryption(db, cfg, RoomNewsSelection(tool.id, credential.id))


async def test_room_run_keeps_captured_profile_when_default_changes(db: AsyncSession) -> None:
    from app.authz.connection_pins import remember_profiles

    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    tool = await _linked_news(db, rows)
    first = await _bind(db, rows, tool)
    cfg = await _configuration(db, rows)
    selected = selected_room_news(cfg.tools_config)
    assert selected is not None
    assert selected == RoomNewsSelection(tool.id, first.id)
    assert cfg.room_execution is not None
    await bind_configured_room_news(db, rows.run, cfg.room_execution, selected)
    remember_profiles(rows.run, cfg.tools_config)
    await db.commit()

    second = await _personal_credential(db, rows.actor)
    await _allow_resource(rows, tool, second)
    other = await credential_binding_service.bind(
        db,
        rows.actor,
        current_authz(),
        resource_type="tool",
        resource_id=tool.id,
        credential_id=second.id,
        is_default=False,
    )
    await credential_binding_service.bind(
        db,
        rows.actor,
        current_authz(),
        resource_type="tool",
        resource_id=tool.id,
        profile_id=other.profile_id,
    )
    await db.commit()
    await _allow_resource(rows, tool, first)
    await require_room_news_selection(db, cfg.room_execution, selected, active=True)
    resumed = await _configuration(db, rows)
    assert selected_room_news(resumed.tools_config) == selected
    assert resumed.tools_config[0]["profile_id"] == cfg.tools_config[0]["profile_id"]
    assert cfg.tools_config[0]["profile_id"] != str(other.profile_id)
