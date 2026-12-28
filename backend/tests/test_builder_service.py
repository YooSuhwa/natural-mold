"""Tests for app.services.builder_service — session CRUD, claim, confirm, helpers."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.resource_lifecycle import LifecycleChange
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.model import Model
from app.models.skill import Skill
from app.models.tool import Tool
from app.models.user import User
from app.schemas.builder import BuilderStatus
from app.services import builder_agent_finalization
from app.services.builder_service import (
    _get_middlewares_catalog,
    claim_for_confirming,
    confirm_build,
    create_session,
    get_agent_by_id,
    get_session,
)
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID


async def _seed_user(db: AsyncSession) -> User:
    user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
    db.add(user)
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))
    return user


async def _seed_model(db: AsyncSession, *, is_default: bool = True) -> Model:
    model = Model(
        provider="openai",
        model_name="gpt-4o",
        display_name="GPT-4o",
        is_default=is_default,
    )
    db.add(model)
    await db.flush()
    return model


async def _seed_tool(db: AsyncSession) -> Tool:
    tool = Tool(
        is_system=True,
        name="Web Search",
        definition_key="builtin:web_search",
        description="Search the web",
        org_id=None,
        tenant_id=None,
    )
    db.add(tool)
    await db.flush()
    return tool


async def _seed_mcp_tools(db: AsyncSession, *, names: list[str]) -> tuple[McpServer, list[McpTool]]:
    """McpServer 한 개 + names 만큼의 McpTool 생성."""
    server = McpServer(
        user_id=TEST_USER_ID,
        name="Example Directory",
        transport="sse",
        url="https://example.com/mcp",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(server)
    await db.flush()
    tools = []
    for name in names:
        mt = McpTool(server_id=server.id, name=name, description=f"{name} desc")
        db.add(mt)
        tools.append(mt)
    await db.flush()
    return server, tools


async def _seed_skills(db: AsyncSession, *, names: list[str]) -> list[Skill]:
    """Test user 의 ``Skill`` row 들을 생성. slug 는 name 소문자 hyphenate."""
    skills = []
    for name in names:
        skill = Skill(
            user_id=TEST_USER_ID,
            name=name,
            slug=name.lower().replace(" ", "-").replace("_", "-"),
            description=f"{name} 가이드",
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        db.add(skill)
        skills.append(skill)
    await db.flush()
    return skills


@pytest.mark.asyncio
async def test_create_session(db: AsyncSession):
    await _seed_user(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "날씨 봇 만들어줘")
    assert session.id is not None
    assert session.status == BuilderStatus.BUILDING
    assert session.user_request == "날씨 봇 만들어줘"
    assert session.user_id == TEST_USER_ID
    assert session.current_phase == 0
    assert session.draft_config is None


@pytest.mark.asyncio
async def test_get_session(db: AsyncSession):
    await _seed_user(db)
    await db.commit()

    created = await create_session(db, unit_context(TEST_USER_ID), "검색 에이전트")
    found = await get_session(db, created.id, unit_context(TEST_USER_ID))
    assert found is not None
    assert found.id == created.id
    assert found.user_request == "검색 에이전트"


@pytest.mark.asyncio
async def test_get_session_not_found(db: AsyncSession) -> None:
    await _seed_user(db)
    result = await get_session(db, uuid.uuid4(), unit_context(TEST_USER_ID))
    assert result is None


@pytest.mark.asyncio
async def test_claim_for_confirming(db: AsyncSession):
    """PREVIEW -> CONFIRMING transition succeeds."""
    await _seed_user(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "테스트")
    session.status = BuilderStatus.PREVIEW
    await db.commit()

    ok = await claim_for_confirming(db, session.id, unit_context(TEST_USER_ID))
    assert ok is True

    reloaded = await get_session(db, session.id, unit_context(TEST_USER_ID))
    assert reloaded is not None
    assert reloaded.status == BuilderStatus.CONFIRMING


@pytest.mark.asyncio
async def test_confirm_build_success(db: AsyncSession):
    """draft_config + model match -> Agent created."""
    await _seed_user(db)
    model = await _seed_model(db)
    await _seed_tool(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "날씨 봇")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Weather Bot",
        "name_ko": "날씨 봇",
        "description": "날씨를 알려주는 봇",
        "system_prompt": "You are a weather bot.",
        "tools": ["Web Search"],
        "middlewares": [],
        "model_name": "GPT-4o",
        "identity_mode": "per_user",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert agent.name == "날씨 봇"
    assert agent.system_prompt == "You are a weather bot."
    assert agent.model_id == model.id
    assert agent.identity_mode == "per_user"

    reloaded = await get_session(db, session.id, unit_context(TEST_USER_ID))
    assert reloaded is not None
    assert reloaded.status == BuilderStatus.COMPLETED
    assert reloaded.agent_id == agent.id


@pytest.mark.asyncio
async def test_confirm_build_leaves_out_disabled_middleware(db: AsyncSession):
    """A recommendation from an older catalog never stores a host shell."""
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "봇")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Bot",
        "system_prompt": "p",
        "tools": [],
        "middlewares": ["tool_retry", "shell_tool", "anthropic_bash_tool"],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert agent.middleware_configs == [{"type": "tool_retry", "params": {}}]


@pytest.mark.asyncio
async def test_confirm_build_uses_fixed_identity_from_draft(db: AsyncSession):
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "스케줄 봇")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Scheduler",
        "name_ko": "스케줄 봇",
        "description": "정해진 시간에 실행되는 봇",
        "system_prompt": "Run on schedule.",
        "tools": [],
        "middlewares": [],
        "model_name": "GPT-4o",
        "identity_mode": "fixed",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert agent.identity_mode == "fixed"


@pytest.mark.asyncio
async def test_confirm_build_links_mcp_tools(db: AsyncSession):
    """MCP 도구 회귀 가드.

    Builder phase3 catalog 는 ``Tool + McpTool`` 모두 노출하므로 phase8
    confirm 도 양쪽을 매칭해야 한다. 사용자가 MCP 서버를 등록해 도구
    이름이 ``McpTool`` 에만 존재할 때 ``confirm_build`` 가 silent drop
    하지 않고 ``agent.mcp_tool_links`` 에 정확히 연결하는지 검증.
    """
    await _seed_user(db)
    await _seed_model(db)
    _, mcp_tools = await _seed_mcp_tools(db, names=["list_departments", "search_employees"])
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "조직도 봇")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "OrgChart",
        "name_ko": "조직도 봇",
        "description": "조직도 QA",
        "system_prompt": "you are an org chart assistant",
        "tools": ["list_departments", "search_employees"],
        "middlewares": [],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert len(agent.tool_links) == 0
    linked_ids = {link.mcp_tool_id for link in agent.mcp_tool_links}
    assert linked_ids == {mt.id for mt in mcp_tools}
    assert {link.mcp_tool_id: link.call_name for link in agent.mcp_tool_links} == {
        tool.id: tool.name for tool in mcp_tools
    }


@pytest.mark.asyncio
async def test_confirm_build_mixed_tool_and_mcp(db: AsyncSession):
    """동일 draft.tools 안에 Tool 과 McpTool 이 섞여 있어도 양쪽 모두 링크."""
    await _seed_user(db)
    await _seed_model(db)
    tool = await _seed_tool(db)
    _, mcp_tools = await _seed_mcp_tools(db, names=["list_departments"])
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "혼합 봇")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Mixed",
        "name_ko": "혼합",
        "description": "d",
        "system_prompt": "p",
        "tools": ["Web Search", "list_departments"],
        "middlewares": [],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert {link.tool_id for link in agent.tool_links} == {tool.id}
    assert {link.mcp_tool_id for link in agent.mcp_tool_links} == {mt.id for mt in mcp_tools}


@pytest.mark.asyncio
async def test_confirm_build_links_skills(db: AsyncSession):
    """Skill 회귀 가드 — Builder 가 skill 을 인지하고 ``agent.skill_links`` 생성.

    이전에는 phase3 카탈로그/추천이 skill 을 노출하지 않아 사용자가 "스킬을
    추가해줘" 라고 명시해도 도구만 추천되고 skill_links 는 항상 비어 있었음.
    catalog + draft_config.tools 흐름이 skill 도 포함하는지 검증.
    """
    await _seed_user(db)
    await _seed_model(db)
    skills = await _seed_skills(db, names=["seat_layout_guide", "evac_procedure"])
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "위치 안내 봇")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Locate",
        "name_ko": "위치 봇",
        "description": "직원 좌석 안내",
        "system_prompt": "p",
        "tools": ["seat_layout_guide", "evac_procedure"],
        "middlewares": [],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert len(agent.tool_links) == 0
    assert len(agent.mcp_tool_links) == 0
    assert {link.skill_id for link in agent.skill_links} == {s.id for s in skills}


@pytest.mark.asyncio
async def test_confirm_build_mixed_tool_mcp_skill(db: AsyncSession):
    """draft.tools 안에 Tool + McpTool + Skill 이 섞여도 모두 정확히 분리 링크."""
    await _seed_user(db)
    await _seed_model(db)
    tool = await _seed_tool(db)
    _, mcp_tools = await _seed_mcp_tools(db, names=["list_departments"])
    skills = await _seed_skills(db, names=["seat_layout_guide"])
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "혼합")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "All",
        "name_ko": "전체",
        "description": "d",
        "system_prompt": "p",
        "tools": ["Web Search", "list_departments", "seat_layout_guide"],
        "middlewares": [],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert {link.tool_id for link in agent.tool_links} == {tool.id}
    assert {link.mcp_tool_id for link in agent.mcp_tool_links} == {mt.id for mt in mcp_tools}
    assert {link.skill_id for link in agent.skill_links} == {s.id for s in skills}


@pytest.mark.asyncio
async def test_confirm_build_skill_cross_user_blocked(db: AsyncSession):
    """다른 사용자의 skill 은 ``Skill.user_id`` ownership 필터로 차단."""
    await _seed_user(db)
    await _seed_model(db)

    other_user_id = uuid.uuid4()
    other = User(id=other_user_id, email="other-skill@test.com", name="Other Skill")
    db.add(other)
    await db.flush()
    db.add(
        Skill(
            user_id=other_user_id,
            name="cross_user_skill",
            slug="cross-user-skill",
            description="d",
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
    )
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "차단")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "X",
        "name_ko": "X",
        "description": "d",
        "system_prompt": "p",
        "tools": ["cross_user_skill"],
        "middlewares": [],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert len(agent.tool_links) == 0
    assert len(agent.mcp_tool_links) == 0
    assert len(agent.skill_links) == 0


@pytest.mark.asyncio
async def test_confirm_build_mcp_cross_user_blocked(db: AsyncSession):
    """다른 사용자의 MCP 도구는 ownership 필터로 차단되어 링크되지 않음."""
    await _seed_user(db)
    await _seed_model(db)

    other_user_id = uuid.uuid4()
    other = User(id=other_user_id, email="other@test.com", name="Other")
    db.add(other)
    await db.flush()
    other_server = McpServer(
        user_id=other_user_id,
        name="Other Server",
        transport="sse",
        url="https://example.com/other",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(other_server)
    await db.flush()
    db.add(McpTool(server_id=other_server.id, name="cross_user_tool"))
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "차단")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "X",
        "name_ko": "X",
        "description": "d",
        "system_prompt": "p",
        "tools": ["cross_user_tool"],
        "middlewares": [],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert len(agent.tool_links) == 0
    assert len(agent.mcp_tool_links) == 0


@pytest.mark.asyncio
async def test_confirm_build_no_model(db: AsyncSession):
    """When model_name doesn't match, fallback to default model."""
    await _seed_user(db)
    model = await _seed_model(db, is_default=True)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "테스트")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Test Agent",
        "name_ko": "테스트 에이전트",
        "description": "desc",
        "system_prompt": "prompt",
        "tools": [],
        "middlewares": [],
        "model_name": "nonexistent-model",
    }
    await db.commit()

    agent = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent is not None
    assert agent.model_id == model.id


@pytest.mark.asyncio
async def test_confirm_build_idempotent(db: AsyncSession):
    """COMPLETED session with agent_id returns existing agent (via service layer)."""
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "테스트")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Bot",
        "name_ko": "봇",
        "description": "d",
        "system_prompt": "p",
        "tools": [],
        "middlewares": [],
        "model_name": "GPT-4o",
    }
    await db.commit()

    agent1 = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent1 is not None
    assert session.status == BuilderStatus.COMPLETED

    agent2 = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert agent2.id == agent1.id
    reloaded = await get_session(db, session.id, unit_context(TEST_USER_ID))
    assert reloaded is not None
    assert reloaded.agent_id == agent1.id


@pytest.mark.asyncio
async def test_builder_confirmation_recovers_on_both_sides_of_the_commit(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()
    context = unit_context(TEST_USER_ID)
    session = await create_session(db, context, "Weather bot")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Weather bot",
        "image_url": f"/api/builder/{session.id}/image/phase6.png",
    }
    session_id = session.id
    await db.commit()

    projection = AsyncMock(side_effect=[RuntimeError("commit interrupted"), LifecycleChange()])
    monkeypatch.setattr(builder_agent_finalization, "on_resource_created", projection)
    with pytest.raises(RuntimeError, match="commit interrupted"):
        await confirm_build(db, session_id, context)
    await db.rollback()
    assert list(await db.scalars(select(Agent.id))) == []
    session = await get_session(db, session_id, context)
    assert session is not None and session.status == BuilderStatus.PREVIEW

    transfer_attempts = []

    def transfer(session_id: uuid.UUID, agent_id: uuid.UUID, _url: str) -> str:
        transfer_attempts.append((session_id, agent_id))
        if len(transfer_attempts) == 1:
            raise OSError("image copy failed")
        return "agent_images/avatar.builder.png"

    monkeypatch.setattr(builder_agent_finalization, "_transfer_builder_image_sync", transfer)
    agent = await confirm_build(db, session_id, context)
    assert agent.image_path is None
    session = await get_session(db, session_id, context)
    assert session is not None
    assert session.status == BuilderStatus.COMPLETED and session.agent_id == agent.id

    again = await confirm_build(db, session_id, context)
    assert again.id == agent.id and again.image_path == "agent_images/avatar.builder.png"
    assert transfer_attempts == [(session_id, agent.id), (session_id, agent.id)]
    assert list(await db.scalars(select(Agent.id))) == [agent.id]
    assert projection.await_count == 2


def test_get_middlewares_catalog():
    """Returns middleware registry as list of dicts."""
    result = _get_middlewares_catalog()
    assert isinstance(result, list)
    assert len(result) > 0
    types = {item["type"] for item in result}
    assert "summarization" not in types
    assert "tool_retry" in types


@pytest.mark.asyncio
async def test_get_default_model_name_from_settings(db: AsyncSession):
    """When settings.default_agent_model is set, it is returned."""
    from unittest.mock import patch as _patch

    from app.services.builder_service import _get_default_model_name

    with _patch("app.config.settings") as mock_settings:
        mock_settings.default_agent_model = "anthropic:claude-3"
        result = await _get_default_model_name(db)
        assert result == "anthropic:claude-3"


@pytest.mark.asyncio
async def test_get_default_model_name_from_db_default(db: AsyncSession):
    """When no env var, returns is_default=True model from DB."""
    from unittest.mock import patch as _patch

    from app.services.builder_service import _get_default_model_name

    user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
    db.add(user)
    model = Model(
        provider="openai",
        model_name="gpt-4o",
        display_name="GPT-4o",
        is_default=True,
    )
    db.add(model)
    await db.commit()

    with _patch("app.config.settings") as mock_settings:
        mock_settings.default_agent_model = ""
        result = await _get_default_model_name(db)
        assert result == "openai:gpt-4o"


@pytest.mark.asyncio
async def test_get_default_model_name_from_db_any(db: AsyncSession):
    """When no default model, returns first model from DB."""
    from unittest.mock import patch as _patch

    from app.services.builder_service import _get_default_model_name

    user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
    db.add(user)
    model = Model(
        provider="anthropic",
        model_name="claude-3-sonnet",
        display_name="Claude 3 Sonnet",
        is_default=False,
    )
    db.add(model)
    await db.commit()

    with _patch("app.config.settings") as mock_settings:
        mock_settings.default_agent_model = ""
        result = await _get_default_model_name(db)
        assert result == "anthropic:claude-3-sonnet"


@pytest.mark.asyncio
async def test_get_default_model_name_empty(db: AsyncSession):
    """When no models in DB, returns empty string."""
    from unittest.mock import patch as _patch

    from app.services.builder_service import _get_default_model_name

    with _patch("app.config.settings") as mock_settings:
        mock_settings.default_agent_model = ""
        result = await _get_default_model_name(db)
        assert result == ""


@pytest.mark.asyncio
async def test_confirm_build_no_draft_config(db: AsyncSession):
    """An approved session requires a persisted draft."""
    await _seed_user(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "테스트")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = None
    await db.commit()

    from app.exceptions import ValidationError

    with pytest.raises(ValidationError) as captured:
        await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert captured.value.code == "NO_DRAFT_CONFIG"


@pytest.mark.asyncio
async def test_confirm_build_no_models_raises(db: AsyncSession):
    """The builder can report that no model is configured without creating an agent."""
    from app.exceptions import ValidationError

    await _seed_user(db)
    await db.commit()

    session = await create_session(db, unit_context(TEST_USER_ID), "테스트")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Bot",
        "name_ko": "봇",
        "description": "d",
        "system_prompt": "p",
        "tools": [],
        "middlewares": [],
        "model_name": "nonexistent",
    }
    await db.commit()

    with pytest.raises(ValidationError, match="사용 가능한 모델이 없습니다") as captured:
        await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert captured.value.code == "MODEL_NOT_FOUND"

    reloaded = await get_session(db, session.id, unit_context(TEST_USER_ID))
    assert reloaded is not None
    assert reloaded.status == BuilderStatus.PREVIEW


@pytest.mark.asyncio
async def test_get_agent_by_id(db: AsyncSession):
    """get_agent_by_id returns agent when found."""
    await _seed_user(db)
    model = await _seed_model(db)
    await db.commit()

    agent = Agent(
        user_id=TEST_USER_ID,
        name="Test Bot",
        description="desc",
        system_prompt="prompt",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.commit()
    await db.refresh(agent)

    found = await get_agent_by_id(db, agent.id, unit_context(TEST_USER_ID))
    assert found is not None
    assert found.name == "Test Bot"


@pytest.mark.asyncio
async def test_get_agent_by_id_not_found(db: AsyncSession) -> None:
    """get_agent_by_id returns None when not found."""
    import uuid as _uuid

    await _seed_user(db)
    found = await get_agent_by_id(db, _uuid.uuid4(), unit_context(TEST_USER_ID))
    assert found is None


AVATAR_OUTFIT = {
    "tint": "#7cbcf0",
    "shape": "normal",
    "top": "sprout",
    "head": "beret",
    "face": "glasses",
    "neck": "scarf",
    "hand": "magnifier",
}


async def _avatar_preview(db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path, avatar):
    from app.config import settings

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()
    context = unit_context(TEST_USER_ID)
    session = await create_session(db, context, "디자이너")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {"name": "Designer", "name_ko": "디자이너", "avatar": avatar(session.id)}
    session_id = session.id
    await db.commit()
    return session_id, context


def _builder_render(card_id: str, appearance=AVATAR_OUTFIT) -> str:
    from app.schemas.office_appearance import builder_render_name

    return builder_render_name(card_id, appearance, 1)


async def _builder_upload(session_id, card_id, appearance, contents: bytes) -> str:
    from app.schemas.office_appearance import OfficeAppearance
    from app.services.agent_avatar_upload import store_builder_avatar

    return await store_builder_avatar(
        session_id,
        uuid.UUID(card_id),
        OfficeAppearance.model_validate(appearance),
        1,
        contents,
    )


def _renders(tmp_path, agent_id) -> list:
    return sorted((tmp_path / str(agent_id)).glob("render-*.png"))


@pytest.mark.asyncio
async def test_confirm_copies_only_the_confirmed_card_upload_once(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    card_a, card_b = str(uuid.uuid4()), str(uuid.uuid4())
    late = {**AVATAR_OUTFIT, "head": "crown"}
    names: dict[str, str] = {}

    def avatar(_session_id):
        return {
            "appearance": AVATAR_OUTFIT,
            "upload_id": _builder_render(card_b),
            "capture_version": 1,
        }

    session_id, context = await _avatar_preview(db, monkeypatch, tmp_path, avatar)
    names["b"] = await _builder_upload(session_id, card_b, AVATAR_OUTFIT, b"card-b")
    names["a"] = await _builder_upload(session_id, card_a, late, b"card-a")

    agent = await confirm_build(db, session_id, context)
    (render,) = _renders(tmp_path, agent.id)
    assert render.read_bytes() == b"card-b"
    assert agent.image_path == str(render)
    assert (agent.image_source, agent.image_appearance_version, agent.image_capture_version) == (
        "3d",
        1,
        1,
    )
    assert (agent.office_appearance, agent.office_appearance_version) == (AVATAR_OUTFIT, 1)
    assert not (tmp_path / str(agent.id) / "avatar.builder.png").exists()

    again = await confirm_build(db, session_id, context)
    assert again.id == agent.id and again.image_path == str(render)
    assert _renders(tmp_path, agent.id) == [render]


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch", ["other_look", "missing", "outside", "none"])
async def test_confirm_saves_the_outfit_alone_without_a_matching_upload(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path, mismatch: str
) -> None:
    card, book = str(uuid.uuid4()), {**AVATAR_OUTFIT, "hand": "book"}
    upload = {
        "other_look": _builder_render(card, book),
        "missing": _builder_render(card),
        "outside": f"../{card}",
        "none": None,
    }[mismatch]

    def avatar(_session_id):
        return {
            "appearance": AVATAR_OUTFIT,
            "upload_id": upload,
            "capture_version": 1 if upload else None,
        }

    session_id, context = await _avatar_preview(db, monkeypatch, tmp_path, avatar)
    await _builder_upload(session_id, card, book, b"edited")
    (tmp_path / "_builder" / f"{card}.png").write_bytes(b"outside")

    agent = await confirm_build(db, session_id, context)
    assert agent.image_path is None and agent.image_source is None
    assert (agent.office_appearance, agent.office_appearance_version) == (AVATAR_OUTFIT, 1)
    assert _renders(tmp_path, agent.id) == []


@pytest.mark.asyncio
async def test_confirm_retries_a_failed_avatar_copy_without_duplicates(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    card = str(uuid.uuid4())

    def avatar(_session_id):
        return {
            "appearance": AVATAR_OUTFIT,
            "upload_id": _builder_render(card),
            "capture_version": 1,
        }

    session_id, context = await _avatar_preview(db, monkeypatch, tmp_path, avatar)
    await _builder_upload(session_id, card, AVATAR_OUTFIT, b"card")
    original = builder_agent_finalization._copy_builder_avatar
    attempts: list[uuid.UUID] = []

    def flaky(session, agent_id, value):
        attempts.append(agent_id)
        if len(attempts) == 1:
            raise OSError("disk full")
        return original(session, agent_id, value)

    monkeypatch.setattr(builder_agent_finalization, "_copy_builder_avatar", flaky)
    agent = await confirm_build(db, session_id, context)
    assert agent.image_path is None and agent.office_appearance_version == 1
    again = await confirm_build(db, session_id, context)
    (render,) = _renders(tmp_path, agent.id)
    assert again.image_path == str(render) and again.image_source == "3d"
    third = await confirm_build(db, session_id, context)
    assert third.image_path == str(render)
    assert len(attempts) == 2
    assert _renders(tmp_path, agent.id) == [render]


@pytest.mark.asyncio
async def test_two_confirms_racing_on_the_same_agent_copy_and_record_the_avatar_once(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from tests.conftest import TestSession

    card = str(uuid.uuid4())

    def avatar(_session_id):
        return {
            "appearance": AVATAR_OUTFIT,
            "upload_id": _builder_render(card),
            "capture_version": 1,
        }

    session_id, context = await _avatar_preview(db, monkeypatch, tmp_path, avatar)
    await _builder_upload(session_id, card, AVATAR_OUTFIT, b"card")
    original_copy = builder_agent_finalization._copy_builder_avatar

    def failing(session, agent_id, value):
        raise OSError("disk full")

    monkeypatch.setattr(builder_agent_finalization, "_copy_builder_avatar", failing)
    agent = await confirm_build(db, session_id, context)
    assert agent.image_path is None
    stamp = agent.updated_at
    monkeypatch.setattr(builder_agent_finalization, "_copy_builder_avatar", original_copy)

    real_transfer = builder_agent_finalization._transfer_builder_avatar
    seen: list[str | None] = []

    async def overlapping(session_db, session, target, value, scope):
        seen.append(target.image_path)
        if len(seen) == 1:
            async with TestSession() as other:
                await confirm_build(other, session_id, context)
        await real_transfer(session_db, session, target, value, scope)

    monkeypatch.setattr(builder_agent_finalization, "_transfer_builder_avatar", overlapping)
    await confirm_build(db, session_id, context)
    assert seen == [None, None]
    (render,) = _renders(tmp_path, agent.id)
    async with TestSession() as fresh:
        stored = await fresh.get(Agent, agent.id)
        assert stored is not None
        assert stored.image_path == str(render) and stored.image_source == "3d"
        assert stored.updated_at > stamp


@pytest.mark.asyncio
async def test_legacy_generated_builder_image_keeps_its_generated_provenance(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path))
    await _seed_user(db)
    await _seed_model(db)
    await db.commit()
    context = unit_context(TEST_USER_ID)
    session = await create_session(db, context, "Weather bot")
    folder = tmp_path / "_builder" / str(session.id)
    folder.mkdir(parents=True)
    (folder / "old.png").write_bytes(b"generated")
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Weather bot",
        "image_url": f"/api/builder/{session.id}/image/old.png",
    }
    session_id = session.id
    await db.commit()

    agent = await confirm_build(db, session_id, context)
    assert agent.image_path == str(tmp_path / str(agent.id) / "avatar.builder.png")
    assert agent.image_source == "generated"
    assert agent.office_appearance is None and agent.office_appearance_version == 0
    assert _renders(tmp_path, agent.id) == []
