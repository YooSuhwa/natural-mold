"""Tests for app.agent_runtime.assistant.tools.write_tools — 18 DB-mutating tools.

The write tools internally create their own DB sessions via async_session_factory.
We monkeypatch that factory to use the test DB session maker throughout.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.conversation import Conversation
from app.models.model import Model
from app.models.tool import AgentToolLink, Tool
from app.models.user import User
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID, TestSession


async def _seed_full(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    """Create User + Model + Agent + Tool + AgentToolLink. Return (agent_id, tool_id)."""
    user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
    db.add(user)
    model = Model(
        provider="openai",
        model_name="gpt-4o",
        display_name="GPT-4o",
        is_default=True,
    )
    db.add(model)
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))
    agent = Agent(
        user_id=user.id,
        name="Write Test Agent",
        description="Agent for write tool tests",
        system_prompt="You are a helpful assistant. Use tools wisely.",
        model_id=model.id,
        model_params={"temperature": 0.7},
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()
    tool = Tool(
        name="Web Search",
        definition_key="builtin:web_search",
        description="Search the web",
        is_system=True,
        org_id=None,
        tenant_id=None,
    )
    db.add(tool)
    await db.flush()
    link = AgentToolLink(agent_id=agent.id, tool_id=tool.id)
    db.add(link)

    tool2 = Tool(
        name="Web Scraper",
        definition_key="builtin:web_scraper",
        description="Scrape web pages",
        is_system=True,
        org_id=None,
        tenant_id=None,
    )
    db.add(tool2)
    await db.commit()
    return agent.id, tool.id


def _find_tool(tools, name: str):
    for t in tools:
        if t.name == name:
            return t
    raise ValueError(f"Tool '{name}' not found")


@pytest.fixture
def patch_write_session():
    """Patch async_session_factory in write_tools + read_tools modules."""
    with (
        patch(
            "app.agent_runtime.assistant.tools.write_tools.async_session_factory",
            TestSession,
        ),
        patch(
            "app.agent_runtime.assistant.tools.read_tools.async_session_factory",
            TestSession,
        ),
    ):
        yield


def _extract_schedule_id(result: str) -> str:
    """Extract schedule ID from create_cron_schedule result string."""
    match = re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        result,
    )
    assert match is not None
    return match.group(0)


def _build_write_tools(db: AsyncSession, agent_id: uuid.UUID):
    from app.agent_runtime.assistant.tools.write_tools import build_write_tools

    return build_write_tools(db, agent_id, unit_context(TEST_USER_ID))


def _build_read_tools(db: AsyncSession, agent_id: uuid.UUID):
    from app.agent_runtime.assistant.tools.read_tools import build_read_tools

    return build_read_tools(db, agent_id, unit_context(TEST_USER_ID))


@pytest.mark.asyncio
async def test_add_tool_to_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_tool_to_agent")

    result = await tool.ainvoke({"tool_names": ["Web Scraper"]})
    assert "추가 완료" in result
    assert "Web Scraper" in result
    from sqlalchemy import select

    assert (
        await db.scalar(
            select(AgentToolLink.call_name)
            .join(Tool, Tool.id == AgentToolLink.tool_id)
            .where(AgentToolLink.agent_id == agent_id, Tool.definition_key == "builtin:web_scraper")
        )
        == "web_scraper"
    )


@pytest.mark.asyncio
async def test_remove_tool_from_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "remove_tool_from_agent")

    result = await tool.ainvoke({"tool_names": ["Web Search"]})
    assert "제거 완료" in result
    assert "Web Search" in result


@pytest.mark.asyncio
async def test_edit_system_prompt(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "edit_system_prompt")

    result = await tool.ainvoke(
        {
            "old_string": "helpful assistant",
            "new_string": "expert analyst",
        }
    )
    assert "수정 완료" in result

    read_tools = _build_read_tools(db, agent_id)
    config_tool = _find_tool(read_tools, "get_agent_config")
    config_result = await config_tool.ainvoke({})
    data = json.loads(config_result)
    assert "expert analyst" in data["system_prompt"]


@pytest.mark.asyncio
async def test_edit_system_prompt_not_found(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "edit_system_prompt")

    result = await tool.ainvoke(
        {
            "old_string": "nonexistent text that does not appear",
            "new_string": "replacement",
        }
    )
    assert "찾을 수 없습니다" in result


@pytest.mark.asyncio
async def test_update_agent_identity_mode(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_agent_identity_mode")

    result = await tool.ainvoke({"identity_mode": "per_user"})
    assert "credential 사용 모드 변경 완료" in result

    read_tools = _build_read_tools(db, agent_id)
    config_tool = _find_tool(read_tools, "get_agent_config")
    config_result = await config_tool.ainvoke({})
    data = json.loads(config_result)
    assert data["identity_mode"] == "per_user"


@pytest.mark.asyncio
async def test_update_agent_identity_mode_rejects_per_user_with_active_schedule(
    db: AsyncSession, patch_write_session
):
    agent_id, _ = await _seed_full(db)
    db.add(
        AgentTrigger(
            agent_id=agent_id,
            user_id=TEST_USER_ID,
            name="Hourly",
            trigger_type="cron",
            schedule_config={"cron_expression": "0 * * * *"},
            input_message="run",
            status="active",
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
    )
    await db.commit()

    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_agent_identity_mode")

    result = await tool.ainvoke({"identity_mode": "per_user"})
    assert "활성 스케줄" in result


@pytest.mark.asyncio
async def test_update_system_prompt(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_system_prompt")

    result = await tool.ainvoke({"new_system_prompt": "Brand new prompt."})
    assert "전체 교체 완료" in result

    read_tools = _build_read_tools(db, agent_id)
    config_tool = _find_tool(read_tools, "get_agent_config")
    config_result = await config_tool.ainvoke({})
    data = json.loads(config_result)
    assert data["system_prompt"] == "Brand new prompt."


@pytest.mark.asyncio
async def test_update_model_config(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_model_config")

    result = await tool.ainvoke({"temperature": 1.5})
    assert "변경 완료" in result
    assert "temperature: 1.5" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True], ids=["current model", "new model"])
@pytest.mark.parametrize(
    ("provider", "model_name", "refused"),
    [
        ("anthropic", "claude-sonnet-5-5", ["temperature", "top_p"]),
        ("openai", "gpt-5-mini", ["temperature", "top_p"]),
        ("openai", "gpt-5.4", ["temperature"]),
        ("anthropic", "claude-opus-4-6", ["top_p"]),
        ("openai", "gpt-4.1", []),
    ],
)
async def test_update_model_config_changes_only_what_the_model_takes(
    db: AsyncSession,
    patch_write_session,
    provider: str,
    model_name: str,
    refused: list[str],
    switch: bool,
):
    agent_id, _ = await _seed_full(db)
    model = Model(provider=provider, model_name=model_name, display_name="Chosen model")
    db.add(model)
    await db.flush()
    agent = await db.get_one(Agent, agent_id)
    if not switch:
        agent.model_id = model.id
    await db.commit()
    tool = _find_tool(_build_write_tools(db, agent_id), "update_model_config")

    asked = {"temperature": 1.2, "top_p": 0.4, "max_tokens": 1000}
    result = await tool.ainvoke({**asked, **({"model_name": "Chosen model"} if switch else {})})

    taken = {name: value for name, value in asked.items() if name not in refused}
    changed, _, explained = result.partition("\n")
    for name in asked:
        assert (f"{name}: " in changed) is (name in taken)
        assert (name in explained) is (name in refused)
    await db.refresh(agent)
    assert agent.model_id == model.id
    assert agent.model_params == {"temperature": 0.7, **taken}

    only_refused = await tool.ainvoke({name: asked[name] for name in refused})
    assert "변경 완료" not in only_refused


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fallback", "only_fallback", "refused"),
    [
        ("gpt-4.1", ["temperature", "top_p"], []),
        ("gpt-5.4", ["top_p"], ["temperature"]),
        ("gpt-5-mini", [], ["temperature", "top_p"]),
    ],
)
async def test_update_model_config_keeps_a_value_that_a_fallback_model_takes(
    db: AsyncSession,
    patch_write_session,
    fallback: str,
    only_fallback: list[str],
    refused: list[str],
):
    agent_id, _ = await _seed_full(db)
    main = Model(provider="anthropic", model_name="claude-sonnet-5-5", display_name="Main")
    spare = Model(provider="openai", model_name=fallback, display_name="Spare")
    db.add_all([main, spare])
    await db.flush()
    agent = await db.get_one(Agent, agent_id)
    agent.model_id = main.id
    agent.model_fallback_list = ["not-an-id", str(spare.id)]
    await db.commit()
    tool = _find_tool(_build_write_tools(db, agent_id), "update_model_config")

    asked = {"temperature": 1.2, "top_p": 0.4}
    result = await tool.ainvoke(asked)

    await db.refresh(agent)
    assert agent.model_params == {"temperature": 0.7} | {k: asked[k] for k in only_fallback}
    lines = result.splitlines()
    noted = [line for line in lines if "Fallback 모델에만" in line]
    unchanged = [line for line in lines if "바꾸지 않은 값" in line]
    assert [name for name in asked if any(name in line for line in noted)] == only_fallback
    assert [name for name in asked if any(name in line for line in unchanged)] == refused


@pytest.mark.asyncio
async def test_update_model_config_invalid(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_model_config")

    result = await tool.ainvoke({"temperature": 3.0})
    assert "0.0~2.0" in result

    result = await tool.ainvoke({"top_p": 1.5})
    assert "0.0~1.0" in result

    result = await tool.ainvoke({"max_tokens": -1})
    assert "양수" in result


@pytest.mark.asyncio
async def test_add_middleware_to_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_middleware_to_agent")

    result = await tool.ainvoke({"middleware_names": ["tool_retry"]})
    assert "추가 완료" in result
    assert "tool_retry" in result


@pytest.mark.asyncio
async def test_add_middleware_already_exists(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_middleware_to_agent")

    assert "추가 완료" in await tool.ainvoke({"middleware_names": ["tool_retry"]})
    result = await tool.ainvoke({"middleware_names": ["tool_retry"]})
    assert "추가할 미들웨어가 없습니다" in result


@pytest.mark.asyncio
async def test_add_middleware_adds_a_type_named_twice_in_one_batch_once(
    db: AsyncSession, patch_write_session
):
    """Two entries of one type fail every run: LangChain refuses duplicate middleware."""
    agent_id, _ = await _seed_full(db)
    tool = _find_tool(_build_write_tools(db, agent_id), "add_middleware_to_agent")

    result = await tool.ainvoke(
        {"middleware_names": ["tool_retry", "model_call_limit", "tool_retry"]}
    )

    assert result == "미들웨어 추가 완료: tool_retry, model_call_limit"
    async with TestSession() as check:
        agent = await check.get(Agent, agent_id)
        assert agent is not None
        assert agent.middleware_configs == [
            {"type": "tool_retry", "params": {}},
            {"type": "model_call_limit", "params": {}},
        ]


@pytest.mark.asyncio
async def test_add_middleware_unknown(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_middleware_to_agent")

    result = await tool.ainvoke({"middleware_names": ["nonexistent_mw"]})
    assert "추가할 미들웨어가 없습니다" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("disabled", ["shell_tool", "anthropic_bash_tool", "llm_tool_emulator"])
async def test_add_middleware_refuses_disabled_types(
    db: AsyncSession, patch_write_session, disabled: str
):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_middleware_to_agent")

    result = await tool.ainvoke({"middleware_names": [disabled]})
    assert "추가할 미들웨어가 없습니다" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", ["summarization", "filesystem", "subagent", "todo_list"])
async def test_add_middleware_refuses_what_the_runtime_installs(
    db: AsyncSession, patch_write_session, installed: str
):
    """The settings screen hides it: stored, it could neither be seen nor run."""
    agent_id, _ = await _seed_full(db)
    tool = _find_tool(_build_write_tools(db, agent_id), "add_middleware_to_agent")

    result = await tool.ainvoke({"middleware_names": [installed]})
    assert "추가할 미들웨어가 없습니다" in result
    async with TestSession() as check:
        agent = await check.get(Agent, agent_id)
        assert agent is not None
        assert not agent.middleware_configs


@pytest.mark.asyncio
async def test_remove_middleware_from_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)

    add_tool = _find_tool(tools, "add_middleware_to_agent")
    await add_tool.ainvoke({"middleware_names": ["tool_retry"]})

    remove_tool = _find_tool(tools, "remove_middleware_from_agent")
    result = await remove_tool.ainvoke({"middleware_names": ["tool_retry"]})
    assert "제거 완료" in result
    assert "tool_retry" in result


@pytest.mark.asyncio
async def test_remove_middleware_not_found(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "remove_middleware_from_agent")

    result = await tool.ainvoke({"middleware_names": ["nonexistent"]})
    assert "해당 미들웨어가 없습니다" in result


async def _create_sibling_agent(db: AsyncSession, name: str = "Sibling Agent") -> uuid.UUID:
    """Create another agent owned by TEST_USER_ID. Assumes _seed_full already ran."""
    from sqlalchemy import select

    from app.models.model import Model

    result = await db.execute(select(Model).limit(1))
    model = result.scalar_one()

    sibling = Agent(
        user_id=TEST_USER_ID,
        name=name,
        description=f"{name} desc",
        system_prompt="sibling prompt",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(sibling)
    await db.commit()
    await db.refresh(sibling)
    return sibling.id


@pytest.mark.asyncio
async def test_add_subagent_to_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    sibling_id = await _create_sibling_agent(db, "Helper")

    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_subagent_to_agent")

    result = await tool.ainvoke({"agent_ids": [str(sibling_id)]})
    assert "추가 완료" in result
    assert "Helper" in result

    from sqlalchemy import select

    from app.models.agent_subagent import AgentSubAgentLink

    res = await db.execute(
        select(AgentSubAgentLink).where(AgentSubAgentLink.parent_agent_id == agent_id)
    )
    links = res.scalars().all()
    assert len(links) == 1
    assert links[0].sub_agent_id == sibling_id


@pytest.mark.asyncio
async def test_add_subagent_self_reference_skipped(db: AsyncSession, patch_write_session):
    """Passing the agent's own id should be skipped, not raise."""
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_subagent_to_agent")

    result = await tool.ainvoke({"agent_ids": [str(agent_id)]})
    assert "자기 참조" in result


@pytest.mark.asyncio
async def test_add_subagent_invalid_uuid_skipped(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_subagent_to_agent")

    result = await tool.ainvoke({"agent_ids": ["not-a-uuid"]})
    assert "잘못된 UUID" in result


@pytest.mark.asyncio
async def test_remove_subagent_from_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    sibling_id = await _create_sibling_agent(db, "ToRemove")

    tools = _build_write_tools(db, agent_id)
    add_tool = _find_tool(tools, "add_subagent_to_agent")
    await add_tool.ainvoke({"agent_ids": [str(sibling_id)]})

    remove_tool = _find_tool(tools, "remove_subagent_from_agent")
    result = await remove_tool.ainvoke({"agent_ids": [str(sibling_id)]})
    assert "제거 완료" in result
    assert "ToRemove" in result

    from sqlalchemy import select

    from app.models.agent_subagent import AgentSubAgentLink

    res = await db.execute(
        select(AgentSubAgentLink).where(AgentSubAgentLink.parent_agent_id == agent_id)
    )
    assert res.scalars().all() == []


@pytest.mark.asyncio
async def test_remove_subagent_not_linked(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "remove_subagent_from_agent")

    result = await tool.ainvoke({"agent_ids": [str(uuid.uuid4())]})
    assert "에이전트에 없습니다" in result


async def _create_skill(db: AsyncSession, name: str) -> uuid.UUID:
    from app.models.skill import Skill

    skill = Skill(
        user_id=TEST_USER_ID,
        name=name,
        slug=name.lower().replace(" ", "-"),
        description=f"{name} desc",
        kind="text",
        storage_path=f"/tmp/skills/{name.lower()}/SKILL.md",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(skill)
    await db.commit()
    await db.refresh(skill)
    return skill.id


@pytest.mark.asyncio
async def test_add_skill_to_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    await _create_skill(db, "MySkill")

    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_skill_to_agent")

    result = await tool.ainvoke({"skill_names": ["MySkill"]})
    assert "추가 완료" in result
    assert "MySkill" in result

    from sqlalchemy import select

    from app.models.skill import AgentSkillLink

    res = await db.execute(select(AgentSkillLink).where(AgentSkillLink.agent_id == agent_id))
    assert len(res.scalars().all()) == 1


@pytest.mark.asyncio
async def test_add_skill_to_agent_unknown(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "add_skill_to_agent")

    result = await tool.ainvoke({"skill_names": ["DoesNotExist"]})
    assert "찾을 수 없습니다" in result


@pytest.mark.asyncio
async def test_remove_skill_from_agent(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    await _create_skill(db, "Removable")

    tools = _build_write_tools(db, agent_id)
    add_tool = _find_tool(tools, "add_skill_to_agent")
    await add_tool.ainvoke({"skill_names": ["Removable"]})

    remove_tool = _find_tool(tools, "remove_skill_from_agent")
    result = await remove_tool.ainvoke({"skill_names": ["Removable"]})
    assert "제거 완료" in result
    assert "Removable" in result


@pytest.mark.asyncio
async def test_remove_skill_not_linked(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "remove_skill_from_agent")

    result = await tool.ainvoke({"skill_names": ["NotLinked"]})
    assert "에이전트에 없습니다" in result


@pytest.mark.asyncio
async def test_update_middleware_config(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)

    add_tool = _find_tool(tools, "add_middleware_to_agent")
    await add_tool.ainvoke({"middleware_names": ["model_call_limit"]})

    tool = _find_tool(tools, "update_middleware_config")
    result = await tool.ainvoke(
        {
            "middleware_name": "model_call_limit",
            "params": {"run_limit": 10},
        }
    )
    assert "변경 완료" in result


@pytest.mark.asyncio
async def test_update_middleware_config_refuses_undeclared_or_bad_params(
    db: AsyncSession, patch_write_session
):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    add_tool = _find_tool(tools, "add_middleware_to_agent")
    await add_tool.ainvoke({"middleware_names": ["model_retry"]})
    tool = _find_tool(tools, "update_middleware_config")

    result = await tool.ainvoke(
        {"middleware_name": "model_retry", "params": {"retry_on": "x", "max_retries": 2}}
    )
    assert "바꿀 수 없습니다" in result and "retry_on" in result
    async with TestSession() as check:
        agent = await check.get(Agent, agent_id)
        assert agent is not None
        assert agent.middleware_configs == [{"type": "model_retry", "params": {}}]


@pytest.mark.asyncio
async def test_update_middleware_config_keeps_older_stored_keys(
    db: AsyncSession, patch_write_session
):
    agent_id, _ = await _seed_full(db)
    agent = await db.get(Agent, agent_id)
    assert agent is not None
    agent.middleware_configs = [{"type": "tool_retry", "params": {"old_knob": True}}]
    await db.commit()
    tool = _find_tool(_build_write_tools(db, agent_id), "update_middleware_config")

    result = await tool.ainvoke({"middleware_name": "tool_retry", "params": {"max_retries": 4}})
    assert "변경 완료" in result
    async with TestSession() as check:
        stored = await check.get(Agent, agent_id)
        assert stored is not None
        assert stored.middleware_configs == [
            {"type": "tool_retry", "params": {"old_knob": True, "max_retries": 4}}
        ]


@pytest.mark.asyncio
async def test_update_middleware_config_not_found(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_middleware_config")

    result = await tool.ainvoke(
        {
            "middleware_name": "nonexistent",
            "params": {"key": "val"},
        }
    )
    assert "찾을 수 없습니다" in result


@pytest.mark.asyncio
async def test_update_chat_openers(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_chat_openers")

    result = await tool.ainvoke({"openers": ["안녕하세요", "도움이 필요하세요?"]})
    assert "2개 설정 완료" in result


@pytest.mark.asyncio
async def test_update_recursion_limit(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_recursion_limit")

    result = await tool.ainvoke({"limit": 50})
    assert "50" in result
    assert "변경" in result


@pytest.mark.asyncio
async def test_update_recursion_limit_out_of_range(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_recursion_limit")

    result = await tool.ainvoke({"limit": 5})
    assert "10~200" in result

    result = await tool.ainvoke({"limit": 300})
    assert "10~200" in result


@pytest.mark.asyncio
async def test_create_cron_schedule_recurring(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "create_cron_schedule")

    result = await tool.ainvoke(
        {
            "schedule_type": "recurring",
            "name": "매 시간 뉴스",
            "message": "매 시간 뉴스 검색",
            "cron_expression": "0 * * * *",
        }
    )
    assert "생성 완료" in result

    trigger = await db.get(AgentTrigger, uuid.UUID(_extract_schedule_id(result)))
    assert trigger is not None
    assert trigger.name == "매 시간 뉴스"
    assert trigger.trigger_type == "cron"
    assert trigger.schedule_config == {"cron_expression": "0 * * * *"}
    assert trigger.timezone == "Asia/Seoul"
    assert trigger.conversation_policy == "schedule_thread"


@pytest.mark.asyncio
async def test_create_cron_schedule_interval(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "create_cron_schedule")

    result = await tool.ainvoke(
        {
            "schedule_type": "interval",
            "name": "10분 모니터링",
            "message": "상태 확인",
            "interval_minutes": 30,
            "timezone": "Asia/Seoul",
            "conversation_policy": "schedule_thread",
            "max_runs": 3,
            "auto_pause_after_failures": 2,
            "stop_condition": "서버가 정상으로 돌아오면",
        }
    )
    assert "생성 완료" in result

    trigger = await db.get(AgentTrigger, uuid.UUID(_extract_schedule_id(result)))
    assert trigger is not None
    assert trigger.name == "10분 모니터링"
    assert trigger.trigger_type == "interval"
    assert trigger.schedule_config == {"interval_minutes": 30}
    assert trigger.timezone == "Asia/Seoul"
    assert trigger.conversation_policy == "schedule_thread"
    assert trigger.max_runs == 3
    assert trigger.auto_pause_after_failures == 2
    assert trigger.stop_condition == "서버가 정상으로 돌아오면"

    update = _find_tool(tools, "update_cron_schedule")
    await update.ainvoke({"schedule_id": str(trigger.id), "message": "상태만 확인"})
    await db.refresh(trigger)
    assert (trigger.input_message, trigger.stop_condition) == (
        "상태만 확인",
        "서버가 정상으로 돌아오면",
    )
    await update.ainvoke({"schedule_id": str(trigger.id), "stop_condition": ""})
    await db.refresh(trigger)
    assert trigger.stop_condition is None


@pytest.mark.asyncio
async def test_create_cron_schedule_one_time(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "create_cron_schedule")

    future = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0, tzinfo=None)
    result = await tool.ainvoke(
        {
            "schedule_type": "one_time",
            "message": "내일 리포트",
            "scheduled_at": future.isoformat(),
        }
    )
    assert "생성 완료" in result


@pytest.mark.asyncio
async def test_create_cron_schedule_missing_cron(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "create_cron_schedule")

    result = await tool.ainvoke(
        {
            "schedule_type": "recurring",
            "message": "test",
        }
    )
    assert "cron_expression이 필요" in result


@pytest.mark.asyncio
async def test_create_cron_schedule_missing_scheduled_at(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "create_cron_schedule")

    result = await tool.ainvoke(
        {
            "schedule_type": "one_time",
            "message": "test",
        }
    )
    assert "scheduled_at이 필요" in result


@pytest.mark.asyncio
async def test_create_cron_schedule_invalid_type(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "create_cron_schedule")

    result = await tool.ainvoke(
        {
            "schedule_type": "invalid",
            "message": "test",
        }
    )
    assert "'recurring' 또는 'one_time'" in result


@pytest.mark.asyncio
async def test_create_cron_schedule_invalid_cron_expression(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "create_cron_schedule")

    result = await tool.ainvoke(
        {
            "schedule_type": "recurring",
            "message": "test",
            "cron_expression": "invalid cron",
        }
    )
    assert "유효하지 않은 cron 표현식" in result


@pytest.mark.asyncio
async def test_update_cron_schedule(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)

    create_tool = _find_tool(tools, "create_cron_schedule")
    create_result = await create_tool.ainvoke(
        {
            "schedule_type": "recurring",
            "message": "매 시간 검색",
            "cron_expression": "0 * * * *",
        }
    )
    schedule_id = _extract_schedule_id(create_result)

    update_tool = _find_tool(tools, "update_cron_schedule")
    result = await update_tool.ainvoke(
        {
            "schedule_id": schedule_id,
            "cron_expression": "30 * * * *",
            "message": "30분마다 검색",
        }
    )
    assert "수정 완료" in result

    trigger = await db.get(AgentTrigger, uuid.UUID(schedule_id))
    assert trigger is not None
    assert trigger.schedule_config == {"cron_expression": "30 * * * *"}
    assert trigger.input_message == "30분마다 검색"


@pytest.mark.asyncio
async def test_update_cron_schedule_validates_uuid_and_datetime_strings(
    db: AsyncSession, patch_write_session
):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)

    conversation = Conversation(
        agent_id=agent_id,
        title="선택 대화",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        agent_name_snapshot="Fixture agent",
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)

    create_tool = _find_tool(tools, "create_cron_schedule")
    create_result = await create_tool.ainvoke(
        {
            "schedule_type": "recurring",
            "message": "매 시간 검색",
            "cron_expression": "0 * * * *",
        }
    )
    schedule_id = _extract_schedule_id(create_result)

    update_tool = _find_tool(tools, "update_cron_schedule")
    result = await update_tool.ainvoke(
        {
            "schedule_id": schedule_id,
            "conversation_policy": "selected_conversation",
            "target_conversation_id": str(conversation.id),
            "end_at": "2035-01-01T00:00:00+09:00",
        }
    )
    assert "수정 완료" in result

    trigger = await db.get(AgentTrigger, uuid.UUID(schedule_id))
    assert trigger is not None
    assert trigger.conversation_policy == "selected_conversation"
    assert trigger.target_conversation_id == conversation.id
    assert trigger.end_at is not None
    assert trigger.end_at.isoformat() == "2034-12-31T15:00:00"


@pytest.mark.asyncio
async def test_update_cron_schedule_by_name_requires_unique_match(
    db: AsyncSession, patch_write_session
):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    create_tool = _find_tool(tools, "create_cron_schedule")
    update_tool = _find_tool(tools, "update_cron_schedule")

    for message in ("첫 번째", "두 번째"):
        result = await create_tool.ainvoke(
            {
                "schedule_type": "recurring",
                "name": "아침 뉴스",
                "message": message,
                "cron_expression": "0 9 * * *",
            }
        )
        assert "생성 완료" in result

    result = await update_tool.ainvoke(
        {
            "schedule_name": "아침 뉴스",
            "cron_expression": "30 9 * * *",
        }
    )
    assert "여러 개" in result
    assert "ID" in result


@pytest.mark.asyncio
async def test_update_cron_schedule_invalid_id(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_cron_schedule")

    result = await tool.ainvoke({"schedule_id": "not-a-uuid"})
    assert "유효하지 않은 스케줄 ID" in result


@pytest.mark.asyncio
async def test_update_cron_schedule_not_found(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "update_cron_schedule")

    result = await tool.ainvoke({"schedule_id": str(uuid.uuid4())})
    assert "찾을 수 없습니다" in result


@pytest.mark.asyncio
async def test_delete_cron_schedule(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)

    create_tool = _find_tool(tools, "create_cron_schedule")
    create_result = await create_tool.ainvoke(
        {
            "schedule_type": "recurring",
            "message": "삭제 테스트",
            "cron_expression": "0 * * * *",
        }
    )
    schedule_id = _extract_schedule_id(create_result)

    delete_tool = _find_tool(tools, "delete_cron_schedule")
    result = await delete_tool.ainvoke({"schedule_id": schedule_id})
    assert "삭제 완료" in result


@pytest.mark.asyncio
async def test_delete_cron_schedule_invalid_id(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "delete_cron_schedule")

    result = await tool.ainvoke({"schedule_id": "bad-id"})
    assert "유효하지 않은 스케줄 ID" in result


@pytest.mark.asyncio
async def test_delete_cron_schedule_not_found(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "delete_cron_schedule")

    result = await tool.ainvoke({"schedule_id": str(uuid.uuid4())})
    assert "찾을 수 없습니다" in result


@pytest.mark.asyncio
async def test_enable_cron_schedule(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)

    create_tool = _find_tool(tools, "create_cron_schedule")
    create_result = await create_tool.ainvoke(
        {
            "schedule_type": "recurring",
            "message": "활성화 테스트",
            "cron_expression": "0 * * * *",
        }
    )
    schedule_id = _extract_schedule_id(create_result)

    tool = _find_tool(tools, "enable_cron_schedule")
    result = await tool.ainvoke({"schedule_id": schedule_id})
    assert "활성화 완료" in result


@pytest.mark.asyncio
async def test_enable_cron_schedule_invalid_id(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "enable_cron_schedule")

    result = await tool.ainvoke({"schedule_id": "not-uuid"})
    assert "유효하지 않은 스케줄 ID" in result


@pytest.mark.asyncio
async def test_enable_cron_schedule_not_found(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "enable_cron_schedule")

    result = await tool.ainvoke({"schedule_id": str(uuid.uuid4())})
    assert "찾을 수 없습니다" in result


@pytest.mark.asyncio
async def test_enable_cron_schedule_returns_fixed_identity_error(
    db: AsyncSession, patch_write_session
):
    agent_id, _ = await _seed_full(db)
    agent = await db.get(Agent, agent_id)
    assert agent is not None
    agent.identity_mode = "per_user"
    trigger = AgentTrigger(
        agent_id=agent_id,
        user_id=TEST_USER_ID,
        name="Paused",
        trigger_type="cron",
        schedule_config={"cron_expression": "0 * * * *"},
        input_message="run",
        status="paused",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(trigger)
    await db.commit()

    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "enable_cron_schedule")

    result = await tool.ainvoke({"schedule_id": str(trigger.id)})
    assert "스케줄 설정이 올바르지 않습니다" in result
    assert "identity_mode must be fixed" in result


@pytest.mark.asyncio
async def test_disable_cron_schedule(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)

    create_tool = _find_tool(tools, "create_cron_schedule")
    create_result = await create_tool.ainvoke(
        {
            "schedule_type": "recurring",
            "message": "비활성화 테스트",
            "cron_expression": "0 * * * *",
        }
    )
    schedule_id = _extract_schedule_id(create_result)

    tool = _find_tool(tools, "disable_cron_schedule")
    result = await tool.ainvoke({"schedule_id": schedule_id})
    assert "비활성화 완료" in result


@pytest.mark.asyncio
async def test_disable_cron_schedule_invalid_id(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "disable_cron_schedule")

    result = await tool.ainvoke({"schedule_id": "not-uuid"})
    assert "유효하지 않은 스케줄 ID" in result


@pytest.mark.asyncio
async def test_disable_cron_schedule_not_found(db: AsyncSession, patch_write_session):
    agent_id, _ = await _seed_full(db)
    tools = _build_write_tools(db, agent_id)
    tool = _find_tool(tools, "disable_cron_schedule")

    result = await tool.ainvoke({"schedule_id": str(uuid.uuid4())})
    assert "찾을 수 없습니다" in result


@pytest.mark.asyncio
async def test_assistant_cannot_close_cycle(db: AsyncSession, patch_write_session):
    from sqlalchemy import select

    from app.models.agent_subagent import AgentSubAgentLink

    parent, _ = await _seed_full(db)
    child = await _create_sibling_agent(db, "Helper")
    for a, b, expected in ((parent, child, "추가 완료"), (child, parent, "순환")):
        tool = _find_tool(_build_write_tools(db, a), "add_subagent_to_agent")
        assert expected in await tool.ainvoke({"agent_ids": [str(b)]})
    assert (
        await db.scalar(select(AgentSubAgentLink).where(AgentSubAgentLink.parent_agent_id == child))
        is None
    )


@pytest.mark.asyncio
async def test_ambiguous_assistant_writes_require_id(db, patch_write_session):
    from sqlalchemy import select

    agent_id, first = await _seed_full(db)
    agent = await db.get_one(Agent, agent_id)
    before = agent.system_prompt
    other = Tool(
        name="Web Search",
        definition_key="builtin:web_search",
        is_system=True,
        org_id=None,
        tenant_id=None,
    )
    db.add(other)
    await db.commit()
    tools = _build_write_tools(db, agent_id)
    add = _find_tool(tools, "add_tool_to_agent")
    remove = _find_tool(tools, "remove_tool_from_agent")
    assert "ID" in await add.ainvoke({"tool_names": ["Web Search"]})
    assert "완료" in await add.ainvoke({"tool_ids": [str(other.id)]})
    assert "ID" in await remove.ainvoke({"tool_names": ["Web Search"]})
    assert "완료" in await remove.ainvoke({"tool_ids": [str(first)]})
    assert list(
        await db.scalars(select(AgentToolLink.tool_id).where(AgentToolLink.agent_id == agent_id))
    ) == [other.id]
    await db.refresh(agent)
    assert before == agent.system_prompt
