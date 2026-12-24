"""Extended tests for app.services.agent_service — update with tool_configs, template, skills."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import RuntimePolicyV1, TodoPolicyV1
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.model import Model
from app.models.skill import Skill
from app.models.template import Template
from app.models.tool import Tool
from app.models.user import User
from app.services.agent_service import create_agent, update_agent
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID, TestSession


async def _seed_all(db: AsyncSession) -> tuple[Model, Tool, Skill, Template]:
    """Seed user, model, tool, skill, and template."""
    user = User(id=TEST_USER_ID, email="test@test.com", name="Test")
    db.add(user)
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))

    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o", is_default=True)
    db.add(model)

    tool = Tool(
        is_system=True,
        name="Web Search",
        definition_key="builtin:web_search",
        description="Search the web",
        org_id=None,
        tenant_id=None,
    )
    db.add(tool)

    skill = Skill(
        name="test_skill",
        slug="test-skill",
        user_id=TEST_USER_ID,
        description="A test skill",
        kind="text",
        storage_path="/tmp/skills/test/SKILL.md",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(skill)

    template = Template(
        name="Weather Bot",
        description="Weather template",
        category="utility",
        system_prompt="You are a weather bot.",
        recommended_tools=["Web Search"],
    )
    db.add(template)

    await db.flush()
    return model, tool, skill, template


@pytest.mark.asyncio
async def test_create_agent_with_template_tools(db: AsyncSession):
    """create_agent auto-links tools from template.recommended_tools."""
    from app.schemas.agent import AgentCreate

    model, tool, _, template = await _seed_all(db)
    await db.commit()

    agent = await create_agent(
        db,
        AgentCreate(
            name="Template Agent",
            system_prompt="test",
            model_id=model.id,
            template_id=template.id,
        ),
        unit_context(TEST_USER_ID),
    )

    assert agent is not None
    assert len(agent.tool_links) == 1
    assert agent.tool_links[0].tool_id == tool.id


@pytest.mark.asyncio
async def test_create_agent_flushes_without_committing(db: AsyncSession):
    """Service mutation stays rollbackable so router audit can share one transaction."""
    from app.schemas.agent import AgentCreate

    model, _, _, _ = await _seed_all(db)
    await db.commit()

    agent = await create_agent(
        db,
        AgentCreate(
            name="Rollback Agent",
            system_prompt="test",
            model_id=model.id,
        ),
        unit_context(TEST_USER_ID),
    )
    agent_id = agent.id
    await db.rollback()

    async with TestSession() as check_db:
        persisted = (
            await check_db.execute(select(Agent).where(Agent.id == agent_id))
        ).scalar_one_or_none()
    assert persisted is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_skill_policy")
async def test_create_agent_with_skills(db: AsyncSession):
    """create_agent with skill_ids creates AgentSkillLink records."""
    from app.schemas.agent import AgentCreate

    model, _, skill, _ = await _seed_all(db)
    await db.commit()

    agent = await create_agent(
        db,
        AgentCreate(
            name="Skill Agent",
            system_prompt="test",
            model_id=model.id,
            skill_ids=[skill.id],
        ),
        unit_context(TEST_USER_ID),
    )

    assert len(agent.skill_links) == 1
    assert agent.skill_links[0].skill_id == skill.id


@pytest.mark.asyncio
async def test_update_agent_tool_ids(db: AsyncSession):
    """update_agent with tool_ids replaces all existing tool links."""
    from app.schemas.agent import AgentCreate, AgentUpdate

    model, tool, _, _ = await _seed_all(db)
    await db.commit()

    agent = await create_agent(
        db,
        AgentCreate(
            name="Agent",
            system_prompt="test",
            model_id=model.id,
            tool_ids=[tool.id],
        ),
        unit_context(TEST_USER_ID),
    )
    assert len(agent.tool_links) == 1

    updated = await update_agent(
        db, agent, AgentUpdate(tool_ids=[]), context=unit_context(TEST_USER_ID)
    )
    assert len(updated.tool_links) == 0


@pytest.mark.asyncio
async def test_update_agent_multiple_fields(db: AsyncSession):
    """update_agent handles multiple field updates at once."""
    from app.schemas.agent import AgentCreate, AgentUpdate, MiddlewareConfigEntry

    model, _, _, _ = await _seed_all(db)
    await db.commit()

    agent = await create_agent(
        db,
        AgentCreate(
            name="Agent",
            system_prompt="original",
            model_id=model.id,
        ),
        unit_context(TEST_USER_ID),
    )

    updated = await update_agent(
        db,
        agent,
        AgentUpdate(
            name="Renamed",
            description="new desc",
            system_prompt="updated prompt",
            is_favorite=True,
            model_params={"temperature": 0.5},
            middleware_configs=[MiddlewareConfigEntry(type="summarization", params={})],
        ),
        context=unit_context(TEST_USER_ID),
    )

    assert updated.name == "Renamed"
    assert updated.description == "new desc"
    assert updated.system_prompt == "updated prompt"
    assert updated.is_favorite is True
    assert updated.model_params == {"temperature": 0.5}
    assert updated.middleware_configs is not None
    assert len(updated.middleware_configs) == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_skill_policy")
async def test_update_agent_skill_ids(db: AsyncSession):
    """update_agent with skill_ids replaces existing skill links."""
    from app.schemas.agent import AgentCreate, AgentUpdate

    model, _, skill, _ = await _seed_all(db)
    await db.commit()

    agent = await create_agent(
        db,
        AgentCreate(
            name="Agent",
            system_prompt="test",
            model_id=model.id,
            skill_ids=[skill.id],
        ),
        unit_context(TEST_USER_ID),
    )
    assert len(agent.skill_links) == 1

    updated = await update_agent(
        db, agent, AgentUpdate(skill_ids=[]), context=unit_context(TEST_USER_ID)
    )
    assert len(updated.skill_links) == 0


@pytest.mark.asyncio
async def test_create_agent_persists_omitted_null_and_explicit_runtime_policy(
    db: AsyncSession,
) -> None:
    from app.schemas.agent import AgentCreate

    model, _, _, _ = await _seed_all(db)
    await db.commit()

    omitted = await create_agent(
        db,
        AgentCreate(name="Omitted", system_prompt="test", model_id=model.id),
        unit_context(TEST_USER_ID),
    )
    explicit_null = await create_agent(
        db,
        AgentCreate(
            name="Null",
            system_prompt="test",
            model_id=model.id,
            runtime_policy=None,
        ),
        unit_context(TEST_USER_ID),
    )
    explicit = await create_agent(
        db,
        AgentCreate(
            name="Explicit",
            system_prompt="test",
            model_id=model.id,
            runtime_policy=RuntimePolicyV1(
                version=1,
                todo=TodoPolicyV1(enabled=False),
            ),
        ),
        unit_context(TEST_USER_ID),
    )

    assert omitted.runtime_policy is None
    assert explicit_null.runtime_policy is None
    assert explicit.runtime_policy == {
        "version": 1,
        "filesystem": {"mode": "artifact_write"},
        "todo": {"enabled": False},
        "summarization": {"mode": "auto"},
    }


@pytest.mark.asyncio
async def test_update_agent_distinguishes_omitted_policy_from_explicit_null(
    db: AsyncSession,
) -> None:
    from app.schemas.agent import AgentCreate, AgentUpdate

    model, _, _, _ = await _seed_all(db)
    await db.commit()
    agent = await create_agent(
        db,
        AgentCreate(
            name="Agent",
            system_prompt="test",
            model_id=model.id,
            runtime_policy=RuntimePolicyV1(
                version=1,
                todo=TodoPolicyV1(enabled=False),
            ),
        ),
        unit_context(TEST_USER_ID),
    )
    original = dict(agent.runtime_policy or {})

    unchanged = await update_agent(
        db, agent, AgentUpdate(name="Renamed"), context=unit_context(TEST_USER_ID)
    )

    assert unchanged.runtime_policy == original

    cleared = await update_agent(
        db, agent, AgentUpdate(runtime_policy=None), context=unit_context(TEST_USER_ID)
    )

    assert cleared.runtime_policy is None


@pytest.mark.asyncio
async def test_agent_response_exposes_stored_effective_and_source_policy(
    db: AsyncSession,
) -> None:
    from app.routers.agents import _agent_to_response
    from app.schemas.agent import AgentCreate

    model, _, _, _ = await _seed_all(db)
    await db.commit()
    legacy = await create_agent(
        db,
        AgentCreate(name="Legacy", system_prompt="test", model_id=model.id),
        unit_context(TEST_USER_ID),
    )
    explicit = await create_agent(
        db,
        AgentCreate(
            name="Explicit",
            system_prompt="test",
            model_id=model.id,
            runtime_policy=RuntimePolicyV1(
                version=1,
                todo=TodoPolicyV1(enabled=False),
            ),
        ),
        unit_context(TEST_USER_ID),
    )

    legacy_response = _agent_to_response(legacy)
    explicit_response = _agent_to_response(explicit)

    assert legacy_response.runtime_policy is None
    assert legacy_response.runtime_policy_source == "legacy_compat"
    assert legacy_response.runtime_policy_effective == RuntimePolicyV1(version=1)
    assert explicit_response.runtime_policy is not None
    assert explicit_response.runtime_policy.todo.enabled is False
    assert explicit_response.runtime_policy_effective.todo.enabled is False
    assert explicit_response.runtime_policy_source == "stored"


@pytest.mark.asyncio
async def test_agent_api_roundtrips_runtime_policy_tristate_and_rejects_malformed(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    model, _, _, _ = await _seed_all(db)
    await db.commit()

    created = await client.post(
        "/api/agents",
        json={
            "name": "Policy API",
            "system_prompt": "test",
            "model_id": str(model.id),
        },
    )

    assert created.status_code == 201
    body = created.json()
    agent_id = body["id"]
    assert body["runtime_policy"] is None
    assert body["runtime_policy_source"] == "legacy_compat"
    assert body["runtime_policy_effective"] == {
        "version": 1,
        "filesystem": {"mode": "artifact_write"},
        "todo": {"enabled": True},
        "summarization": {"mode": "auto"},
    }

    explicit = await client.put(
        f"/api/agents/{agent_id}",
        json={"runtime_policy": {"version": 1, "todo": {"enabled": False}}},
    )
    omitted = await client.put(f"/api/agents/{agent_id}", json={"description": "kept"})
    fetched = await client.get(f"/api/agents/{agent_id}")

    assert explicit.status_code == 200
    assert omitted.status_code == 200
    assert fetched.status_code == 200
    assert omitted.json()["runtime_policy"]["todo"]["enabled"] is False
    assert omitted.json()["runtime_policy_effective"]["todo"]["enabled"] is False
    assert omitted.json()["runtime_policy_source"] == "stored"
    assert fetched.json()["runtime_policy"]["todo"]["enabled"] is False
    assert fetched.json()["runtime_policy_effective"]["todo"]["enabled"] is False
    assert fetched.json()["runtime_policy_source"] == "stored"

    cleared = await client.put(f"/api/agents/{agent_id}", json={"runtime_policy": None})

    assert cleared.status_code == 200
    assert cleared.json()["runtime_policy"] is None
    assert cleared.json()["runtime_policy_source"] == "legacy_compat"
    assert cleared.json()["runtime_policy_effective"]["todo"]["enabled"] is True

    malformed = await client.put(
        f"/api/agents/{agent_id}",
        json={"runtime_policy": {"version": 1, "todo": {"enabled": 0}}},
    )
    unknown = await client.put(
        f"/api/agents/{agent_id}",
        json={"runtime_policy": {"version": 2}},
    )

    assert malformed.status_code == 422
    assert unknown.status_code == 422


@pytest.mark.asyncio
async def test_agent_api_clears_description_and_fallbacks_only_with_empty_values(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """The settings page clears with "" and []; null and a missing field keep what is saved."""
    model, _, _, _ = await _seed_all(db)
    fallback = Model(provider="openai", model_name="gpt-4o-mini", display_name="GPT-4o mini")
    db.add(fallback)
    await db.commit()
    saved = {"description": "Old description", "model_fallback_ids": [str(fallback.id)]}
    created = await client.post(
        "/api/agents",
        json={"name": "Clear", "system_prompt": "test", "model_id": str(model.id), **saved},
    )
    assert created.status_code == 201
    url = f"/api/agents/{created.json()['id']}"

    for untouched in ({"name": "Renamed"}, {"description": None, "model_fallback_ids": None}):
        kept = await client.put(url, json=untouched)
        assert {key: kept.json()[key] for key in saved} == saved

    cleared = await client.put(url, json={"description": "", "model_fallback_ids": []})
    assert cleared.status_code == 200
    fetched = (await client.get(url)).json()
    assert not fetched["description"]
    assert fetched["model_fallback_ids"] == []


@pytest.mark.asyncio
async def test_update_agent_uses_current_model_credential_and_can_unlink(db):
    from app.credentials.tenant_encryption import seal
    from app.models.credential import Credential
    from app.schemas.agent import AgentCreate, AgentUpdate

    model, *_ = await _seed_all(db)
    ctx = unit_context(TEST_USER_ID)
    cred = Credential(
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        name="chat fixture",
        definition_key="openai",
    )
    await seal(cred, {"api_key": "fake-only"}, db=db)
    db.add(cred)
    await db.commit()
    agent = await create_agent(
        db, AgentCreate(name="Chat", system_prompt="test", model_id=model.id), ctx
    )
    await update_agent(db, agent, AgentUpdate(llm_credential_id=cred.id), context=ctx)
    await db.commit()
    await db.refresh(agent)
    assert agent.llm_credential_id == cred.id and agent.llm_credential_delegated_by == TEST_USER_ID
    await update_agent(db, agent, AgentUpdate(name="Changed"), context=ctx)
    assert agent.llm_credential_id == cred.id
    await update_agent(db, agent, AgentUpdate(llm_credential_id=None), context=ctx)
    assert agent.llm_credential_id is None and agent.llm_credential_delegated_by is None
    for field, value in [("definition_key", "anthropic"), ("status", "disabled")]:
        from fastapi import HTTPException

        old = getattr(cred, field)
        setattr(cred, field, value)
        await db.flush()
        with pytest.raises(HTTPException) as err:
            await update_agent(db, agent, AgentUpdate(llm_credential_id=cred.id), context=ctx)
        assert err.value.status_code == 422
        setattr(cred, field, old)


@pytest.mark.asyncio
async def test_image_registration_never_reroutes_a_chat_key(db):
    from app.agent_runtime.credential_resolution import usable_chat_key
    from app.credentials.tenant_encryption import seal
    from app.models.credential import Credential

    model, *_ = await _seed_all(db)
    cred = Credential(
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        name="image",
        definition_key="openai_compatible",
    )
    base = "https://example.org/v1"
    await seal(cred, {"api_key": "fixture", "base_url": base, "image_model": "image"}, db=db)
    db.add(cred)
    await db.flush()
    assert await usable_chat_key(cred, model) is None
    model.provider = "openai_compatible"
    model.base_url = "https://different.example/v1"
    assert await usable_chat_key(cred, model) is None
    model.base_url = base
    assert await usable_chat_key(cred, model, automatic=True) is None
    assert await usable_chat_key(cred, model) == "fixture"
