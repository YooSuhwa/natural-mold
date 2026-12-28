import csv
from datetime import UTC, datetime, timedelta
from io import StringIO
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.agent_workflow import AgentWorkflowLink
from app.models.authz import ResourceGrant
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.mcp_tool import AgentMcpToolLink
from app.models.model import Model
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink
from app.models.workflow import Workflow
from app.services import agent_register
from app.tools.tiers import mcp_tier
from tests.authz.d04_support import OTHER_ORG_ID, add_server, add_tool
from tests.authz.e01_support import add_agent, add_credential, add_skill
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import (
    FAR_ORG_ID,
    FAR_TENANT_ID,
    FOREIGN,
    ME,
    OTHER,
    TEST_ORG_ID,
    TEST_TENANT_ID,
    grant_company_role,
    grant_org_role,
    seed_world,
)

REGISTER = f"/api/tenants/{TEST_TENANT_ID}/agent-register"
NOW = datetime(2026, 12, 12, 8, 32, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def _world(db: AsyncSession) -> None:
    await seed_world(db)


def _read(response: Response) -> dict[UUID, dict[str, str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["cache-control"] == "private, no-store"
    reader = csv.DictReader(StringIO(response.content.decode("utf-8-sig")))
    assert reader.fieldnames and "에이전트 ID" in reader.fieldnames
    agents = {}
    for row in reader:
        key = UUID(row["에이전트 ID"])
        assert key not in agents
        agents[key] = row
    return agents


@pytest.mark.parametrize("role", ["admin", "auditor"])
async def test_register_covers_all_active_company_agents_only(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    role: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_register, "_BATCH", 1)
    await grant_company_role(db, ME.id, role)
    mine = await add_agent(db)
    mine.name = "=테스트, 이름"
    sibling = await add_agent(db, owner=FOREIGN.id)
    sibling.org_id = OTHER_ORG_ID
    far = await add_agent(db)
    far.org_id, far.tenant_id = FAR_ORG_ID, FAR_TENANT_ID
    archived = await add_agent(db)
    archived.archived_at = NOW
    inactive = await add_agent(db)
    inactive.status = "inactive"
    await db.commit()
    with acting_as(test_app, ME, TEST_ORG_ID):
        rows = _read(await client.get(REGISTER))
    assert rows[mine.id]["에이전트 이름"] == "'=테스트, 이름"
    assert rows[sibling.id]["조직 ID"] == str(OTHER_ORG_ID)
    assert rows[sibling.id]["소유자 ID"] == str(FOREIGN.id)
    assert rows[mine.id]["마지막 실행 (UTC)"] == ""
    assert far.id not in rows
    assert archived.id not in rows
    assert inactive.id not in rows


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("=1+1", "'=1+1"),
        ("  @SUM(1)", "'  @SUM(1)"),
        ("\t-1+1", "'\t-1+1"),
        ("＝1＋1", "'＝1＋1"),
        ("재고;=1+1", "재고;'=1+1"),
        ("재고; +1", "재고;' +1"),
        ("재고\n=1+1", "재고\n'=1+1"),
        ('재고;"=1+1;', "재고;'\"=1+1;"),
        ('재고; "=1+1', "재고;' \"=1+1"),
        ('재고\n"=1+1', "재고\n'\"=1+1"),
        ("재고-발주 1+1 도우미 a=b", "재고-발주 1+1 도우미 a=b"),
    ],
)
async def test_a_name_never_opens_as_a_spreadsheet_formula(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI, name: str, shown: str
) -> None:
    await grant_company_role(db, ME.id, "admin")
    agent = await add_agent(db)
    agent.name = name
    await db.commit()
    with acting_as(test_app, ME, TEST_ORG_ID):
        rows = _read(await client.get(REGISTER))
    assert rows[agent.id]["에이전트 이름"] == shown


async def test_register_requires_a_company_role_even_for_platform_and_org_admins(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    await grant_org_role(db, OTHER.id, "admin")
    for actor in (ME, OTHER):
        with acting_as(test_app, actor, TEST_ORG_ID):
            assert (await client.get(REGISTER)).status_code == 403
    await grant_company_role(db, ME.id, "admin")
    with acting_as(test_app, ME, TEST_ORG_ID):
        assert (await client.get(f"/api/tenants/{FAR_TENANT_ID}/agent-register")).status_code == 404
        assert _read(await client.get(REGISTER)) == {}


async def _add_runs(db: AsyncSession, agent: Agent) -> None:
    conversation = Conversation(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        agent_id=agent.id,
        agent_name_snapshot=agent.name,
        user_id=ME.id,
        title="대화 원문",
        last_activity_at=NOW,
    )
    db.add(conversation)
    await db.flush()
    for start in (NOW, NOW - timedelta(days=1)):
        db.add(
            ConversationRun(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                agent_id=agent.id,
                conversation_id=conversation.id,
                user_id=ME.id,
                source="ui",
                status="completed",
                started_at=start.replace(tzinfo=None),
                input_preview="저장된 메시지",
            )
        )


async def test_register_shows_metadata_and_active_permissions_without_content(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    await grant_company_role(db, ME.id, "auditor")
    agent = await add_agent(db, owner=OTHER.id)
    agent.system_prompt = "개별 지침"
    await _add_runs(db, agent)
    model = await db.get(Model, agent.model_id)
    assert model is not None
    model.model_name = "test-model-v2"
    fallback = Model(provider="test", model_name="fallback-v3", display_name="예비")
    db.add(fallback)
    await db.flush()
    agent.model_fallback_list = [str(fallback.id)]
    credential = await add_credential(db)
    credential.data_encrypted = "저장한 암호문"
    tool = await add_tool(db, name="기상")
    tool.credential_id = credential.id
    tool.parameters = {"url": "https://endpoint.invalid"}
    server, mcp_tool = await add_server(db, name="보고서")
    server.credential_mode = "per_user"
    mcp_tool.approved_fingerprint = "a" * 64
    skill = await add_skill(db, owner=ME.id, slug="summary")
    skill.version = "1.5"
    skill.source_kind = "marketplace"
    workflow = Workflow(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=OTHER.id,
        name="주간 확인",
        draft_definition={},
        published_version_no=7,
    )
    db.add(workflow)
    await db.flush()
    db.add_all(
        [
            AgentToolLink(agent_id=agent.id, tool_id=tool.id),
            AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id),
            AgentSkillLink(agent_id=agent.id, skill_id=skill.id),
            AgentWorkflowLink(agent_id=agent.id, workflow_id=workflow.id),
        ]
    )
    for relation, state, expires_at in (
        ("viewer", "active", None),
        ("manager", "revoked", None),
        ("editor", "active", datetime(2000, 1, 1, tzinfo=UTC)),
    ):
        db.add(
            ResourceGrant(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                resource_type="agent",
                resource_id=agent.id,
                principal_type="user",
                principal_id=ME.id,
                relation=relation,
                state=state,
                expires_at=expires_at,
            )
        )
    await db.commit()
    with acting_as(test_app, ME, TEST_ORG_ID):
        response = await client.get(REGISTER)
    row = _read(response)[agent.id]
    assert "2026-12-12T08:32:00" in row["마지막 실행 (UTC)"]
    assert "openai" in row["모델 (출처·버전)"] and "test-model-v2" in row["모델 (출처·버전)"]
    assert "fallback-v3" in row["모델 (출처·버전)"]
    assert str(credential.id) in row["연결 계정"]
    assert "사용자별" in row["연결 계정"]
    assert "viewer" in row["권한"] and str(ME.id) in row["권한"]
    assert "manager" not in row["권한"] and "editor" not in row["권한"]
    assert row["최고 위험 등급"] == "3"
    tools = row["도구 (출처·버전·등급)"]
    assert "기상" in tools and "http_request" in tools
    assert "보고서-tool" in tools and "a" * 64 in tools
    assert "주간 확인" in tools and "v7 · 1등급" in tools
    assert "1.5" in row["스킬 (출처·버전)"] and "marketplace" in row["스킬 (출처·버전)"]
    for private in (
        "저장한 암호문",
        "개별 지침",
        "저장된 메시지",
        "대화 원문",
        "endpoint.invalid",
        server.url,
    ):
        assert private and private not in response.text


async def test_register_uses_the_effective_tier_of_the_current_mcp_definition(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    await grant_company_role(db, ME.id, "admin")
    agent = await add_agent(db)
    server, mcp = await add_server(db, name="통계")
    mcp.risk_tier = 1
    mcp.risk_tier_fingerprint = mcp_tier(mcp, server).tool_fingerprint
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp.id))
    await db.commit()
    with acting_as(test_app, ME, TEST_ORG_ID):
        reviewed = _read(await client.get(REGISTER))[agent.id]
        assert reviewed["최고 위험 등급"] == "1"
        assert "1등급" in reviewed["도구 (출처·버전·등급)"]
        mcp.description = "월간 통계"
        await db.commit()
        changed = _read(await client.get(REGISTER))[agent.id]
        assert changed["최고 위험 등급"] == "2"
        assert "2등급" in changed["도구 (출처·버전·등급)"]


async def test_register_tracks_delegated_skill_version_and_connection_after_repair(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI
) -> None:
    await grant_company_role(db, ME.id, "auditor")
    agent = await add_agent(db)
    skill = await add_skill(db, owner=OTHER.id, slug="calendar-summary")
    skill.source_kind = "git"
    skill.source_commit = "a" * 40
    credential = await add_credential(db, owner=OTHER.id)
    link = AgentSkillLink(
        agent_id=agent.id,
        skill_id=skill.id,
        config={"credential_bindings": {"calendar": str(credential.id)}},
    )
    delegation = ResourceGrant(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        resource_type="skill",
        resource_id=skill.id,
        principal_type="agent",
        principal_id=agent.id,
        grant_kind="delegation",
        relation="consumer",
    )
    db.add_all([link, delegation])
    await db.commit()
    permission = f"위임 · skill:{skill.id} · consumer"
    with acting_as(test_app, ME, TEST_ORG_ID):
        first = _read(await client.get(REGISTER))[agent.id]
        assert permission in first["권한"]
        assert skill.name in first["스킬 (출처·버전)"]
        assert "git" in first["스킬 (출처·버전)"] and "a" * 40 in first["스킬 (출처·버전)"]
        assert str(credential.id) in first["연결 계정"]

        delegation.state, link.link_status = "revoked", "broken"
        await db.commit()
        revoked = _read(await client.get(REGISTER))[agent.id]
        assert permission not in revoked["권한"]
        assert skill.name not in revoked["스킬 (출처·버전)"]
        assert str(credential.id) not in revoked["연결 계정"]
        assert revoked["최고 위험 등급"] == "0"

        delegation.state, link.link_status = "active", "active"
        skill.source_commit = "b" * 40
        await db.commit()
        restored = _read(await client.get(REGISTER))[agent.id]
        assert permission in restored["권한"]
        assert (
            "b" * 40 in restored["스킬 (출처·버전)"]
            and "a" * 40 not in restored["스킬 (출처·버전)"]
        )
        assert str(credential.id) in restored["연결 계정"]
