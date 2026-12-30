from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import (
    AGENT_IDENTITY_FIXED,
    AGENT_IDENTITY_PER_USER,
    AgentRunIdentity,
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.protocol_usage_normalization import InputRate
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_policy import resolve_runtime_policy
from app.authz.org_context import OrgContext
from app.authz.runtime_access_planner import RuntimeAccessPlan, RuntimeAccessPlanner
from app.credentials.run_subject import subject_for_agent
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.model import Model
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.feature_setting_helpers import enable_child_instructions

DEFAULT_ASK = {"allowed_decisions": ["approve", "reject"]}


def _agent(
    *,
    agent_id: uuid.UUID,
    user_id: uuid.UUID,
    name: str,
    model: Model,
    identity_mode: str = AGENT_IDENTITY_FIXED,
) -> Agent:
    agent = Agent(
        id=agent_id,
        user_id=user_id,
        name=name,
        description=f"{name} role",
        system_prompt=f"{name} prompt",
        model_id=model.id,
        model=model,
        runtime_name=make_agent_runtime_name(agent_id),
        identity_mode=identity_mode,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    agent.tool_links = []
    agent.mcp_tool_links = []
    agent.skill_links = []
    agent.sub_agent_links = []
    return agent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enable_child_tasks", "run_path"), [(False, "chat"), (True, "chat"), (False, "trigger")]
)
async def test_build_subagents_config_uses_child_identity_tools_skills_and_interrupts(
    enable_child_tasks: bool,
    run_path: str,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.delegated_child_control import task_lifecycles
    from app.agent_runtime.subagents import build_subagents_config

    enable_child_instructions(monkeypatch, enable_child_tasks)
    owner_id = uuid.uuid4()
    caller_id = uuid.uuid4()
    await ensure_unit_scope(
        db,
        CurrentUser(
            id=owner_id,
            email=f"{owner_id}@example.com",
            name="Subagent owner",
            is_super_user=False,
        ),
    )
    parent_model = Model(
        id=uuid.uuid4(),
        provider="openai",
        model_name="gpt-4o",
        display_name="GPT-4o",
    )
    child_model = Model(
        id=uuid.uuid4(),
        provider="anthropic",
        model_name="claude-sonnet-4-5",
        display_name="Claude",
        cost_per_input_token=Decimal("0.000002"),
        cost_per_output_token=Decimal("0.00001"),
        cost_per_cache_read_token=Decimal("0.0000001"),
        cost_per_cache_write_token=Decimal("0.0000025"),
    )
    parent = _agent(
        agent_id=uuid.uuid4(),
        user_id=owner_id,
        name="Parent",
        model=parent_model,
    )
    child = _agent(
        agent_id=uuid.uuid4(),
        user_id=owner_id,
        name="Researcher",
        model=child_model,
        identity_mode=AGENT_IDENTITY_PER_USER,
    )
    asks = {"interrupt_on": {"write_file": DEFAULT_ASK}}
    child.middleware_configs = [{"type": "human_in_the_loop", "params": asks}]
    parent.sub_agent_links = [
        AgentSubAgentLink(
            parent_agent_id=parent.id,
            sub_agent_id=child.id,
            sub_agent=child,
            position=0,
        )
    ]
    db.add_all([parent_model, child_model, parent, child])
    await db.commit()
    parent_identity = resolve_agent_run_identity(
        agent_id=parent.id,
        agent_owner_user_id=parent.user_id,
        runtime_name=parent.runtime_name,
        identity_mode=parent.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=caller_id,
    )
    parent_cfg = AgentConfig(
        org_context=unit_context(owner_id),
        provider=parent_model.provider,
        model_name=parent_model.model_name,
        api_key="parent-key",
        base_url=None,
        system_prompt=parent.system_prompt,
        tools_config=[{"name": "parent_only_tool"}],
        thread_id=str(uuid.uuid4()),
        agent_id=str(parent.id),
        agent_name=parent.name,
        user_id=str(parent.user_id),
        agent_owner_user_id=str(parent.user_id),
        caller_user_id=str(caller_id),
        credential_subject_user_id=str(parent_identity.credential_subject_user_id),
        identity_mode=parent_identity.identity_mode,
        agent_runtime_name=parent_identity.runtime_name,
        run_path=run_path,
    )

    observed_cfgs: list[AgentConfig] = []

    async def fake_prepare_runtime_components(
        cfg: AgentConfig,
        *,
        is_trigger_mode: bool,
        include_ask_user: bool,
        include_agent_memory_file: bool,
        scope_offload_backend: bool,
    ) -> SimpleNamespace:
        observed_cfgs.append(cfg)
        assert is_trigger_mode is False
        assert include_ask_user is False
        assert include_agent_memory_file is False
        assert scope_offload_backend is False
        child_tool = MagicMock()
        child_tool.name = "child_only_tool"
        return SimpleNamespace(
            model=MagicMock(),
            tools=[child_tool],
            middleware=[],
            system_prompt=cfg.system_prompt,
            skills_sources=["/runtime/thread-1/agents/agent_child/skills/"],
            permissions=[],
            interrupt_on={
                "child_only_tool": True,
                "write_file": dict(DEFAULT_ASK),
                "edit_file": dict(DEFAULT_ASK),
            },
        )

    async def fake_build_tools_config(
        agent: Agent,
        **kwargs: object,
    ) -> list[dict[str, object]]:
        assert agent is child
        identity = cast(AgentRunIdentity, kwargs["identity"])
        assert identity.credential_subject_user_id == caller_id
        return [{"name": "child_only_tool"}]

    monkeypatch.setattr(
        "app.agent_runtime.subagents.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="child-key"),
    )
    monkeypatch.setattr(
        "app.agent_runtime.subagents.chat_service.build_tools_config",
        fake_build_tools_config,
    )

    def fake_agent_skills(
        agent: Agent, context: OrgContext, plan: object = None
    ) -> list[dict[str, str]]:
        assert context == parent_cfg.org_context
        return [{"slug": "child-skill"}] if agent is child else []

    monkeypatch.setattr(
        "app.agent_runtime.subagents.chat_service.build_agent_skills", fake_agent_skills
    )

    async def fake_plan(planner: RuntimeAccessPlanner, agent: Agent, **_: object):
        subject = subject_for_agent(agent, planner.context, planner.identity)
        return RuntimeAccessPlan(agent, subject, (), (), (), ())

    monkeypatch.setattr(RuntimeAccessPlanner, "plan", fake_plan)
    monkeypatch.setattr(
        "app.agent_runtime.subagents._prepare_runtime_components",
        fake_prepare_runtime_components,
    )

    subagents, display_names = await build_subagents_config(
        parent,
        db=db,
        parent_cfg=parent_cfg,
        is_trigger_mode=False,
    )

    targets = task_lifecycles(subagents)
    assert list(targets) == ([child.runtime_name] if enable_child_tasks else [])
    if enable_child_tasks:
        binding = targets[child.runtime_name]
        assert binding.child_agent_id == child.id
        assert binding.conversation_id == uuid.UUID(parent_cfg.thread_id)
        assert binding.context == parent_cfg.org_context
    assert display_names == {child.runtime_name: "Researcher"}
    assert len(subagents) == 1
    spec = subagents[0]
    assert spec["name"] == child.runtime_name
    assert "Researcher" in spec["description"]
    assert spec["tools"][0].name == "child_only_tool"
    assert spec["skills"] == ["/runtime/thread-1/agents/agent_child/skills/"]
    asks = spec["interrupt_on"]
    if run_path == "chat":
        assert json.loads(json.dumps(asks)) == asks and asks["write_file"] == DEFAULT_ASK
    else:
        assert asks["write_file"] != DEFAULT_ASK
        assert DEFAULT_ASK.items() <= asks["write_file"].items()
    assert asks["child_only_tool"] is True and asks["edit_file"] == DEFAULT_ASK
    assert observed_cfgs[0].provider == "anthropic"
    assert observed_cfgs[0].api_key == "child-key"
    assert observed_cfgs[0].credential_subject_user_id == str(caller_id)
    assert observed_cfgs[0].runtime_policy is parent_cfg.runtime_policy
    assert observed_cfgs[0].run_path == "subagent"
    rate = parent_cfg.child_spend_models[child.runtime_name].input_rate
    assert isinstance(rate, InputRate) and rate == 0.000002
    assert (rate.cache_read, rate.cache_write) == (0.0000001, 0.0000025)


@pytest.mark.parametrize("new_archived_child", [False, True])
async def test_leaf_uses_the_locked_tree_without_loading_runtime_relationships(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, new_archived_child: bool
) -> None:
    from app.agent_runtime.subagents import build_subagents_config
    from app.services import chat_service
    from tests.authz.execution_gateway_testkit import seed_graph

    owner = await seed_graph(db)
    parent = await chat_service.get_agent_with_tools(db, owner.agent_id, owner.context)
    assert parent is not None and parent.sub_agent_links == []
    model = parent.model
    cfg = AgentConfig(
        org_context=owner.context,
        provider=model.provider,
        model_name=model.model_name,
        api_key=None,
        base_url=None,
        system_prompt="test",
        tools_config=[],
        thread_id=str(owner.conversation_ids[0]),
        agent_id=str(owner.agent_id),
        user_id=str(owner.context.user_id),
    )
    reload_runtime = AsyncMock(side_effect=AssertionError("unexpected graph hydration"))
    monkeypatch.setattr(chat_service, "get_run_agent_with_tools", reload_runtime)
    if new_archived_child:
        child = Agent(
            org_id=parent.org_id,
            tenant_id=parent.tenant_id,
            user_id=parent.user_id,
            name="Archived child",
            model_id=model.id,
            system_prompt="test",
            archived_at=datetime.now(UTC).replace(tzinfo=None),
        )
        db.add(child)
        await db.flush()
        db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id))
        await db.commit()
        assert parent.sub_agent_links == []
        with pytest.raises(AppError) as error:
            await build_subagents_config(parent, db=db, parent_cfg=cfg, is_trigger_mode=False)
        assert error.value.code == "AGENT_ARCHIVED"
    else:
        assert await build_subagents_config(
            parent, db=db, parent_cfg=cfg, is_trigger_mode=False
        ) == ([], {})
        assert parent.model is model and parent.sub_agent_links == []
    reload_runtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_build_subagents_config_rejects_archived_child_before_private_runtime_effects(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.subagents import build_subagents_config

    owner_id = uuid.uuid4()
    await ensure_unit_scope(
        db,
        CurrentUser(
            id=owner_id,
            email=f"{owner_id}@example.com",
            name="Archived child owner",
            is_super_user=False,
        ),
    )
    model = Model(
        id=uuid.uuid4(),
        provider="openai",
        model_name="task-12",
        display_name="Task 12",
    )
    parent = _agent(agent_id=uuid.uuid4(), user_id=owner_id, name="Parent", model=model)
    child = _agent(agent_id=uuid.uuid4(), user_id=owner_id, name="Child", model=model)
    child.archived_at = datetime.now(UTC).replace(tzinfo=None)
    child.archived_by = owner_id
    parent.sub_agent_links = [
        AgentSubAgentLink(
            parent_agent_id=parent.id,
            sub_agent_id=child.id,
            sub_agent=child,
            position=0,
        )
    ]
    db.add_all([model, parent, child])
    await db.commit()
    secret = AsyncMock()
    tools = AsyncMock()
    runtime = AsyncMock()
    monkeypatch.setattr("app.agent_runtime.subagents.resolve_llm_api_key_for_agent", secret)
    monkeypatch.setattr("app.agent_runtime.subagents.chat_service.build_tools_config", tools)
    monkeypatch.setattr("app.agent_runtime.subagents._prepare_runtime_components", runtime)
    parent_cfg = AgentConfig(
        org_context=unit_context(owner_id),
        provider=model.provider,
        model_name=model.model_name,
        api_key="parent-key",
        base_url=None,
        system_prompt=parent.system_prompt,
        tools_config=[],
        thread_id="task-12",
        agent_id=str(parent.id),
        agent_name=parent.name,
        user_id=str(owner_id),
        agent_owner_user_id=str(owner_id),
        caller_user_id=str(owner_id),
        credential_subject_user_id=str(owner_id),
        identity_mode=parent.identity_mode,
        agent_runtime_name=parent.runtime_name,
    )

    with pytest.raises(AppError) as caught:
        await build_subagents_config(parent, db=db, parent_cfg=parent_cfg, is_trigger_mode=False)

    assert caught.value.code == "AGENT_ARCHIVED"
    secret.assert_not_awaited()
    tools.assert_not_awaited()
    runtime.assert_not_awaited()


def test_stored_policy_child_keeps_own_scope_without_memory_or_runnable_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deepagents.middleware.filesystem import _check_fs_permission

    from app.agent_runtime.runtime_component_builder import _MOLDY_ACTOR_ID_KEY, build_agent
    from app.agent_runtime.runtime_policy_capabilities import build_stored_filesystem_permissions

    captured: dict[str, object] = {}
    parent_permissions = build_stored_filesystem_permissions(
        thread_id="thread-1",
        agent_id="parent-agent",
        user_id="owner",
        selected_skill_slugs=["parent-skill"],
        agent_runtime_name=None,
        include_agent_memory_file=True,
        mode="artifact_write",
    )
    child_permissions = build_stored_filesystem_permissions(
        thread_id="thread-1",
        agent_id="child-agent",
        user_id="owner",
        selected_skill_slugs=["child-skill"],
        agent_runtime_name="agent_child",
        include_agent_memory_file=False,
        mode="artifact_write",
    )
    execute_tool = MagicMock()
    execute_tool.name = "execute_in_skill"
    read_tool = MagicMock()
    read_tool.name = "read_file"
    write_tool = MagicMock()
    write_tool.name = "write_file"
    task_tool = MagicMock()
    task_tool.name = "task"
    todo_tool = MagicMock()
    todo_tool.name = "write_todos"
    safe_tool = MagicMock()
    safe_tool.name = "safe_search"

    def capture_create(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(
        "app.agent_runtime.runtime_component_builder.create_deep_agent",
        capture_create,
    )
    build_agent(
        MagicMock(),
        [],
        "prompt",
        permissions=parent_permissions,
        subagents=[
            {
                "name": "agent_child",
                "description": "child",
                "system_prompt": "child",
                "tools": [execute_tool, read_tool, write_tool, task_tool, todo_tool, safe_tool],
                "permissions": child_permissions,
                _MOLDY_ACTOR_ID_KEY: uuid.uuid4(),
            }
        ],
        runtime_policy=resolve_runtime_policy(
            {"version": 1, "filesystem": {"mode": "artifact_write"}}
        ),
    )

    specs = cast(list[dict[str, object]], captured["subagents"])
    general_purpose = next(spec for spec in specs if spec["name"] == "general-purpose")
    general_permissions = general_purpose["permissions"]
    assert isinstance(general_permissions, list)
    assert (
        _check_fs_permission(
            general_permissions,
            "read",
            "/runtime/thread-1/skills/parent-skill/SKILL.md",
        )
        == "allow"
    )
    assert (
        _check_fs_permission(
            general_permissions,
            "read",
            "/agents/parent-agent/AGENTS.md",
        )
        == "deny"
    )
    child = next(spec for spec in specs if spec["name"] == "agent_child")
    effective_permissions = child["permissions"]
    assert isinstance(effective_permissions, list)
    assert (
        _check_fs_permission(
            effective_permissions,
            "read",
            "/runtime/thread-1/agents/agent_child/skills/child-skill/SKILL.md",
        )
        == "allow"
    )
    assert (
        _check_fs_permission(
            effective_permissions,
            "read",
            "/agents/parent-agent/AGENTS.md",
        )
        == "deny"
    )
    assert (
        _check_fs_permission(
            effective_permissions,
            "read",
            "/agents/child-agent/AGENTS.md",
        )
        == "deny"
    )
    assert child["tools"] == [safe_tool]


def test_stored_inspect_parent_caps_adversarial_child_write_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deepagents.middleware.filesystem import FilesystemMiddleware, _check_fs_permission

    from app.agent_runtime.runtime_component_builder import _MOLDY_ACTOR_ID_KEY, build_agent
    from app.agent_runtime.runtime_policy_capabilities import build_stored_filesystem_permissions

    captured: dict[str, object] = {}
    parent_permissions = build_stored_filesystem_permissions(
        thread_id="thread-1",
        agent_id="parent-agent",
        user_id="owner",
        selected_skill_slugs=[],
        agent_runtime_name=None,
        include_agent_memory_file=True,
        mode="inspect",
    )
    broader_child_permissions = build_stored_filesystem_permissions(
        thread_id="thread-1",
        agent_id="child-agent",
        user_id="owner",
        selected_skill_slugs=["child-skill"],
        agent_runtime_name="agent_child",
        include_agent_memory_file=True,
        mode="artifact_write",
    )
    write_tool = MagicMock()
    write_tool.name = "write_file"
    execute_tool = MagicMock()
    execute_tool.name = "execute"

    def capture_create(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(
        "app.agent_runtime.runtime_component_builder.create_deep_agent",
        capture_create,
    )
    build_agent(
        MagicMock(),
        [],
        "prompt",
        permissions=parent_permissions,
        subagents=[
            {
                "name": "agent_child",
                "description": "child",
                "system_prompt": "child",
                "tools": [write_tool, execute_tool],
                "permissions": broader_child_permissions,
                _MOLDY_ACTOR_ID_KEY: uuid.uuid4(),
            }
        ],
        runtime_policy=resolve_runtime_policy({"version": 1, "filesystem": {"mode": "inspect"}}),
    )

    specs = cast(list[dict[str, object]], captured["subagents"])
    child = next(spec for spec in specs if spec["name"] == "agent_child")
    effective_permissions = child["permissions"]
    assert isinstance(effective_permissions, list)
    assert (
        _check_fs_permission(
            effective_permissions,
            "read",
            "/runtime/thread-1/agents/agent_child/skills/child-skill/SKILL.md",
        )
        == "allow"
    )
    assert (
        _check_fs_permission(
            effective_permissions,
            "write",
            "/conversations/thread-1/escape.md",
        )
        == "deny"
    )
    assert child["tools"] == []
    middleware = cast(list[FilesystemMiddleware], child["middleware"])
    assert tuple(tool.name for tool in middleware[0].tools) == (
        "ls",
        "read_file",
        "glob",
        "grep",
    )
