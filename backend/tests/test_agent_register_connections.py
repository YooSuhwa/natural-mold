from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import MODEL_ORGS_KEY, with_designation
from app.authz.registration_state import fingerprint
from app.connections import registry
from app.models.authz import ResourceGrant
from app.models.connection_profile import ConnectionProfile
from app.models.mcp_tool import AgentMcpToolLink
from app.models.model import Model
from app.models.organization import Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.resource_policy import ResourcePolicy
from app.models.tool import AgentToolLink
from app.services.model_service import model_version
from app.tool_gateway.provider_catalog import provider_configs
from app.tools.tiers import mcp_tier, tool_tier
from tests.authz.d04_support import OTHER_ORG_ID, add_server, add_tool
from tests.authz.e01_support import add_agent, add_credential
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import (
    FOREIGN,
    ME,
    OTHER,
    TEST_ORG_ID,
    TEST_TENANT_ID,
    grant_company_role,
    seed_world,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.connections.fakes import DelegatedProvider
from tests.test_agent_register_api import REGISTER, _read

TOOLS = "도구 (출처·버전·등급)"
MODELS = "모델 (출처·버전)"
ACCOUNTS = "연결 계정"
TIER = "최고 위험 등급"


@pytest.fixture(autouse=True)
async def _auditor(db: AsyncSession) -> None:
    await seed_world(db)
    await grant_company_role(db, ME.id, "auditor")


async def _rows(client: AsyncClient, test_app: FastAPI) -> dict[UUID, dict[str, str]]:
    with acting_as(test_app, ME, TEST_ORG_ID):
        return _read(await client.get(REGISTER))


async def test_catalog_version_changes_on_the_same_model_and_respects_designated_orgs(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    agent = await add_agent(db)
    primary = await db.get_one(Model, agent.model_id)
    backup = Model(
        tenant_id=TEST_TENANT_ID, provider="test", model_name="backup", display_name="예비"
    )
    db.add(backup)
    await db.flush()
    agent.model_fallback_list = [str(backup.id)]
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = with_designation(tenant.settings, MODEL_ORGS_KEY, backup.id, [TEST_ORG_ID])
    await db.commit()
    first = (await _rows(client, test_app))[agent.id][MODELS]
    original = model_version(primary)
    designated = model_version(backup, [TEST_ORG_ID])
    assert original in first and designated in first
    assert "플랫폼" in first and "회사" in first
    primary.cost_per_cache_read_token = Decimal("0.001")
    tenant.settings = with_designation(
        tenant.settings, MODEL_ORGS_KEY, backup.id, [TEST_ORG_ID, OTHER_ORG_ID]
    )
    await db.commit()
    changed = (await _rows(client, test_app))[agent.id][MODELS]
    assert str(primary.id) in changed and str(backup.id) in changed
    assert model_version(primary) in changed and original not in changed
    assert (
        model_version(backup, [TEST_ORG_ID, OTHER_ORG_ID]) in changed and designated not in changed
    )


async def test_only_approved_available_tools_determine_risk_and_show_search_pins(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    agent = await add_agent(db)
    active = await add_tool(db, name="기온")
    active.risk_tier = 1
    active.risk_tier_fingerprint = tool_tier(active).tool_fingerprint
    db.add(AgentToolLink(agent_id=agent.id, tool_id=active.id, pinned=True))
    for state in ("disabled", "pending", "rejected", "policy"):
        tool = await add_tool(db, name=state)
        tool.risk_tier = 3
        if state == "disabled":
            tool.enabled = False
        elif state == "policy":
            db.add(
                ResourcePolicy(
                    tenant_id=TEST_TENANT_ID, resource_key=f"tool:{tool.id}", enabled=False
                )
            )
        else:
            tool.registration_state = state
        db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, pinned=True))
    for state in ("disabled", "pending", "rejected", "changed", "app", "server"):
        server, mcp = await add_server(db, name=f"{state}-mcp")
        mcp.risk_tier = 3
        if state == "disabled":
            mcp.enabled = False
        elif state == "server":
            server.registration_state = "pending"
        elif state == "changed":
            server.registration_fingerprint = fingerprint(server)
            server.url = "https://other.example.test"
        elif state == "app":
            mcp.metadata_json = {"ui": {"visibility": ["app"]}}
        else:
            mcp.review_state = state
        db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp.id, pinned=True))
    await db.commit()
    row = (await _rows(client, test_app))[agent.id]
    assert row[TIER] == "1"
    assert "기온" in row[TOOLS] and "항상 표시" in row[TOOLS]
    assert tool_tier(active).tool_fingerprint in row[TOOLS]
    assert f"tool:{active.id}" in row[TOOLS]
    for excluded in (
        "disabled",
        "pending",
        "rejected",
        "policy",
        "changed",
        "app-mcp",
        "server-mcp",
    ):
        assert excluded not in row[TOOLS]
    server, mcp = await add_server(db, name="통계")
    mcp.approved_fingerprint = "a" * 64
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp.id))
    await db.commit()
    changed = (await _rows(client, test_app))[agent.id]
    assert f"mcp:{mcp.id}" in changed[TOOLS]
    assert "통계-tool" in changed[TOOLS] and "고정 안 함" in changed[TOOLS]
    assert "a" * 64 in changed[TOOLS] and mcp_tier(mcp, server).tool_fingerprint in changed[TOOLS]
    assert changed[TIER] == str(mcp_tier(mcp, server).effective_tier)


async def test_owner_and_caller_account_selection_are_distinct_without_exposing_personal_accounts(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    fixed, caller, unrelated = (
        await add_agent(db, owner=OTHER.id),
        await add_agent(db),
        await add_agent(db),
    )
    caller.identity_mode = "per_user"
    tool = await add_tool(db, name="내 일정")
    tool.credential_mode = "per_user"
    tool.credential_definition_key = "http_bearer"
    credential = await add_credential(db, owner=OTHER.id)
    credential.name = "등록한 개인 이름"
    profile = ConnectionProfile(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=OTHER.id,
        provider_key="moldy",
        label="개인 일정 이름",
        definition_key=credential.definition_key,
        credential_id=credential.id,
        account_hint="식별 정보",
        status="active",
    )
    db.add(profile)
    await db.flush()
    binding = ResourceCredentialBinding(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=OTHER.id,
        resource_id=tool.id,
        resource_type="tool",
        profile_id=profile.id,
        credential_id=credential.id,
        is_default=True,
    )
    db.add(binding)
    db.add_all(
        AgentToolLink(agent_id=agent.id, tool_id=tool.id) for agent in (fixed, caller, unrelated)
    )
    await db.commit()
    rows = await _rows(client, test_app)
    assert "소유자" in rows[fixed.id][ACCOUNTS] and "기본 계정" in rows[fixed.id][ACCOUNTS]
    assert "호출자" in rows[caller.id][ACCOUNTS]
    assert "계정 선택 필요" in rows[caller.id][ACCOUNTS]
    db.add(
        ResourceGrant(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            resource_type="agent",
            resource_id=caller.id,
            relation="consumer",
            principal_type="organization",
            principal_id=TEST_ORG_ID,
        )
    )
    await db.commit()
    assert "기본 계정" in (await _rows(client, test_app))[caller.id][ACCOUNTS]
    assert "계정 선택 필요" in rows[unrelated.id][ACCOUNTS]
    for row in rows.values():
        for private in (
            str(profile.id),
            profile.label,
            credential.name,
            str(credential.id),
            "식별 정보",
        ):
            assert private not in str(row)
    tool.credential_definition_key = "other_service"
    await db.commit()
    stale = (await _rows(client, test_app))[fixed.id]
    assert "계정 선택 필요" in stale[ACCOUNTS]
    assert stale[TIER] == "0"
    tool.credential_definition_key = credential.definition_key
    binding.is_default = False
    await db.commit()
    assert "계정 선택 필요" in (await _rows(client, test_app))[fixed.id][ACCOUNTS]


@pytest.fixture
def adapter() -> Iterator[DelegatedProvider]:
    provider = DelegatedProvider()
    registry.register(provider)
    try:
        yield provider
    finally:
        registry.unregister(provider.key)


async def test_external_catalog_only_reports_enabled_chat_tools_and_eligible_account_states(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    adapter: DelegatedProvider,
) -> None:
    fixed = await add_agent(db, owner=OTHER.id)
    stranger = await add_agent(db)
    caller = await add_agent(db)
    caller.identity_mode = "per_user"
    elsewhere = await add_agent(db, owner=FOREIGN.id)
    elsewhere.identity_mode = "per_user"
    elsewhere.org_id = OTHER_ORG_ID
    profile = ConnectionProfile(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=OTHER.id,
        provider_key=adapter.key,
        definition_key="calendar",
        label="개인 이름",
        external_account_ref="가상의 계정 번호",
        account_hint="계정 힌트",
        status="active",
        is_default=True,
    )
    db.add(profile)
    await db.commit()
    hidden = await _rows(client, test_app)
    assert "provider:" not in str(hidden)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**(tenant.settings or {}), "connection_providers": {adapter.key: True}}
    await db.commit()
    [config] = await provider_configs(db, unit_context(OTHER.id), fixed.id, "synthetic")
    key = config["resource_key"]
    assert key not in str((await _rows(client, test_app))[caller.id])
    share = ResourceGrant(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        resource_type="agent",
        resource_id=caller.id,
        relation="consumer",
        principal_type="user",
        principal_id=OTHER.id,
    )
    db.add(share)
    await db.commit()
    active = await _rows(client, test_app)
    owner = active[fixed.id]
    assert key in owner[TOOLS] and config["tool_fingerprint"] in owner[TOOLS]
    assert owner[TIER] == str(config["effective_tier"])
    assert "소유자 본인 대화" in owner[ACCOUNTS] and "실행 시 고정" in owner[ACCOUNTS]
    assert "호출자" in active[caller.id][ACCOUNTS] and key in active[caller.id][TOOLS]
    assert key not in str(active[stranger.id]) and key not in str(active[elsewhere.id])
    for private in (
        profile.label,
        str(profile.id),
        "가상의 계정 번호",
        "계정 힌트",
        adapter.docs_url,
    ):
        assert private not in str(active)
    share.state = "revoked"
    await db.commit()
    assert key not in str((await _rows(client, test_app))[caller.id])
    profile.is_default = False
    await db.commit()
    pending = (await _rows(client, test_app))[fixed.id]
    assert "계정 선택 필요" in pending[ACCOUNTS]
    assert key not in pending[TOOLS] and pending[TIER] == "0"
    profile.is_default = True
    profile.status = "auth_needed"
    await db.commit()
    paused = (await _rows(client, test_app))[fixed.id]
    assert "재로그인 필요" in paused[ACCOUNTS] and key not in paused[TOOLS] and paused[TIER] == "0"
    profile.status = "active"
    rule = ResourcePolicy(tenant_id=TEST_TENANT_ID, resource_key=key, enabled=False)
    db.add(rule)
    await db.commit()
    assert key not in str(await _rows(client, test_app))
    rule.enabled = True
    await db.commit()
    assert key in (await _rows(client, test_app))[fixed.id][TOOLS]
    tenant.settings = {**tenant.settings, "connection_providers": {adapter.key: False}}
    await db.commit()
    assert key not in str(await _rows(client, test_app))
    tenant.settings = {**tenant.settings, "connection_providers": {adapter.key: True}}
    await db.commit()
    assert key in (await _rows(client, test_app))[fixed.id][TOOLS]
    assert not adapter.calls


async def test_blocked_mcp_tool_is_not_usable_by_the_only_caller(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    agent = await add_agent(db)
    server, mcp = await add_server(db, name="문서", owner=OTHER.id)
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp.id))
    block = ResourceGrant(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        resource_type="mcp_tool",
        resource_id=mcp.id,
        relation="blocked",
        principal_type="user",
        principal_id=agent.user_id,
    )
    db.add(block)
    await db.commit()
    hidden = (await _rows(client, test_app))[agent.id]
    assert server.name not in hidden[TOOLS]
    assert hidden[TIER] == "0"
    block.state = "revoked"
    await db.commit()
    assert mcp.name in (await _rows(client, test_app))[agent.id][TOOLS]


async def test_same_company_other_organization_attachments_do_not_enter_the_running_inventory(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
) -> None:
    agent = await add_agent(db)
    other_tool = await add_tool(db, owner=FOREIGN.id, org=OTHER_ORG_ID, name="다른 조직의 도구")
    other_server, other_mcp = await add_server(db, owner=FOREIGN.id, name="다른 조직의 서버")
    other_server.org_id = OTHER_ORG_ID
    db.add_all(
        [
            AgentToolLink(agent_id=agent.id, tool_id=other_tool.id),
            AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=other_mcp.id),
        ]
    )
    await db.commit()
    row = (await _rows(client, test_app))[agent.id]
    assert other_tool.name not in row[TOOLS]
    assert other_server.name not in row[TOOLS]
    assert row[TIER] == "0"


@pytest.mark.parametrize("mode", ["shared", "per_user"])
@pytest.mark.parametrize(
    ("definition", "offset", "usable"),
    [
        ("http_bearer", -1, False),
        ("http_bearer", 0, True),
        ("http_bearer", None, True),
        ("mcp_oauth2", -1, True),
    ],
)
async def test_register_applies_the_same_utc_expiry_as_execution(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    mode: str,
    definition: str,
    offset: int | None,
    usable: bool,
) -> None:
    agent = await add_agent(db)
    tool = await add_tool(db, name="교통")
    credential = await add_credential(db, definition_key=definition)
    if offset is not None:
        credential.expires_on = datetime.now(UTC).date() + timedelta(days=offset)
    tool.credential_mode = mode
    tool.credential_definition_key = definition
    if mode == "shared":
        tool.credential_id = credential.id
    else:
        db.add(
            ResourceCredentialBinding(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                user_id=agent.user_id,
                resource_id=tool.id,
                resource_type="tool",
                credential_id=credential.id,
                is_default=True,
            )
        )
    tool.risk_tier = 3
    tool.risk_tier_fingerprint = tool_tier(tool).tool_fingerprint
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
    await db.commit()
    assert credential.status == "active"
    row = (await _rows(client, test_app))[agent.id]
    assert row[TIER] == ("3" if usable else "0")
    assert ("연결 대기" in row[TOOLS]) is (not usable)
    assert ("사용 중" in row[ACCOUNTS] or "기본 계정" in row[ACCOUNTS]) is usable
    if not usable:
        assert "만료" in row[ACCOUNTS]
    if mode == "per_user":
        assert str(credential.id) not in row[ACCOUNTS]
