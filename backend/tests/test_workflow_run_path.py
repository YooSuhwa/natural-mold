"""Execution source contracts across identity, authorization, memory and attribution."""

from __future__ import annotations

import uuid
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import memory_paths
from app.agent_runtime.identity import (
    AGENT_IDENTITY_FIXED,
    AGENT_IDENTITY_PER_USER,
    AgentIdentityError,
    AgentRunSource,
    resolve_agent_run_identity,
)
from app.agent_runtime.memory_paths import MemoryPathAccess, memory_access
from app.agent_runtime.runtime.memory_context import memory_write_policy_in
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_preparation_bindings import _runtime_preparation_bindings
from app.agent_runtime.subagents import _child_source, build_subagents_config
from app.authz.tuple_types import RUN_SOURCES
from app.credentials.run_subject import subject_for_agent
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services import chat_service
from app.services.agent_invocation_service import (
    AgentInvocationPrincipal,
    InvocationSource,
    _source_to_agent_run_source,
    build_agent_config_for_loaded_agent,
)
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
from app.services.prepared_run_children import PreparedChildren, resolve_prepared_children
from app.tenancy.attribution import attribute_child, attribute_run
from tests.authz.execution_gateway_testkit import seed_graph
from tests.authz.unit_scope_fixture import unit_context

OWNER, RUNNER = uuid.uuid4(), uuid.uuid4()


def _source_config(path: str) -> AgentConfig:
    return AgentConfig(
        provider="openai",
        model_name="test",
        api_key=None,
        base_url=None,
        system_prompt="test",
        tools_config=[],
        thread_id=str(uuid.uuid4()),
        org_context=unit_context(RUNNER),
        run_path=path,
    )


def _identity(mode: str, source: AgentRunSource, caller: uuid.UUID | None = RUNNER) -> Any:
    return resolve_agent_run_identity(
        agent_id=uuid.uuid4(),
        agent_owner_user_id=OWNER,
        runtime_name="agent_abcdef12",
        identity_mode=mode,
        source=source,
        caller_user_id=caller,
    )


def _agent(mode: str) -> Agent:
    return cast(Agent, SimpleNamespace(id=uuid.uuid4(), user_id=OWNER, identity_mode=mode))


def test_a_workflow_step_reads_agent_memory_and_writes_none() -> None:
    assert memory_access("workflow") == MemoryPathAccess(
        user_scope=False, agent_scope=True, write_tools=False, memo_mount=False
    )
    assert memory_paths.allowed_scopes_for("workflow", "both") == "agent"
    assert memory_paths.allowed_scopes_for("workflow", "user") is None
    assert memory_paths._RUN_SOURCES["WORKFLOW"] == "workflow"


@pytest.mark.asyncio
async def test_a_resumed_workflow_step_keeps_its_path(monkeypatch: pytest.MonkeyPatch) -> None:
    first = SimpleNamespace(run_source="WORKFLOW")

    async def origin(*_: Any) -> Any:
        return first

    monkeypatch.setattr(memory_paths, "origin_run", origin)
    assert await memory_paths.origin_run_path(cast(Any, None), cast(Any, first)) == "workflow"


def test_per_user_agents_act_as_the_person_who_started_the_workflow() -> None:
    assert _identity(
        AGENT_IDENTITY_PER_USER, AgentRunSource.WORKFLOW
    ).credential_subject_user_id == (RUNNER)
    assert _identity(AGENT_IDENTITY_FIXED, AgentRunSource.WORKFLOW).credential_subject_user_id == (
        OWNER
    )
    with pytest.raises(AgentIdentityError):
        _identity(AGENT_IDENTITY_PER_USER, AgentRunSource.WORKFLOW, caller=None)
    with pytest.raises(AgentIdentityError):
        _identity(AGENT_IDENTITY_PER_USER, AgentRunSource.TRIGGER)


@pytest.mark.parametrize("mode", [AGENT_IDENTITY_PER_USER, AGENT_IDENTITY_FIXED])
def test_the_authorization_subject_carries_the_workflow_source(mode: str) -> None:
    subject = subject_for_agent(
        _agent(mode), unit_context(RUNNER), _identity(mode, AgentRunSource.WORKFLOW)
    )
    assert subject.principal.run_source == "WORKFLOW"
    assert subject.principal.kind == ("user" if mode == AGENT_IDENTITY_PER_USER else "agent")


def test_mcp_delegations_cover_workflow_runs() -> None:
    assert "WORKFLOW" in RUN_SOURCES


def test_attribution_bills_the_runner_as_a_person() -> None:
    context = unit_context(RUNNER)
    run = attribute_run("workflow", context, _agent(AGENT_IDENTITY_PER_USER))
    assert (run.run_source, run.invoker_type) == ("WORKFLOW", "user")
    assert run.on_behalf_of_user_id == run.credential_subject_user_id == RUNNER
    fixed = attribute_run("workflow", context, _agent(AGENT_IDENTITY_FIXED))
    assert fixed.credential_subject_user_id == OWNER
    child = attribute_child(run, _agent(AGENT_IDENTITY_PER_USER))
    assert (child.run_source, child.credential_subject_user_id) == ("SUBAGENT", RUNNER)
    assert attribute_run("trigger", context, _agent(AGENT_IDENTITY_PER_USER)).invoker_type == (
        "schedule"
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [("chat", "CHAT"), ("trigger", "TRIGGER"), ("workflow", "WORKFLOW"), ("api", "CHANNEL")],
)
def test_invocation_source_reaches_the_credential_principal(
    source: InvocationSource, expected: str
) -> None:
    identity = _identity(AGENT_IDENTITY_FIXED, _source_to_agent_run_source(source))
    subject = subject_for_agent(_agent(AGENT_IDENTITY_FIXED), unit_context(RUNNER), identity)
    assert subject.principal.run_source == expected
    assert subject.account_user_id == OWNER


@pytest.mark.parametrize("source", ["chat", "trigger", "api", "workflow"])
async def test_a_resumed_run_is_prepared_for_whoever_started_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, source: InvocationSource
) -> None:
    """The owner approves in the inbox. Only a run the owner started in a chat is told who
    that is."""
    owner = await seed_graph(db)
    thread, context = owner.conversation_ids[0], owner.context
    await ensure_conversation_runtime_policy(db, ConversationPolicyTarget(thread, context))
    agent = await chat_service.get_agent_with_tools(db, owner.agent_id, context)
    assert agent is not None
    for module in ("agent_invocation_service", "conversation_stream_service"):
        key = f"app.services.{module}.resolve_llm_api_key_for_agent"
        monkeypatch.setattr(key, AsyncMock(return_value="sk-test"))
    user = CurrentUser(context.user_id, "owner@example.com", "Owner", "김민수")
    started_by = {
        "chat": AgentInvocationPrincipal.chat_user(user),
        "trigger": AgentInvocationPrincipal.trigger_owner(user.id),
        "api": AgentInvocationPrincipal.api_key(
            key_id=uuid.uuid4(), owner_user_id=user.id, external_user_id=None
        ),
        "workflow": AgentInvocationPrincipal.workflow_runner(user.id),
    }
    first = await build_agent_config_for_loaded_agent(
        db,
        agent,
        context=context,
        thread_id=str(thread),
        principal=started_by[source],
        source=source,
        current_user=user if source == "chat" else None,
    )
    resumed = await resolve_agent_context(db, thread, user, context=context, run_path=source)

    def prepared_for(cfg: AgentConfig) -> tuple[Any, ...]:
        assert cfg.access_plan is not None
        return cfg.caller_user_id, cfg.access_plan.subject, cfg.model_system_prompt

    assert prepared_for(resumed) == prepared_for(first)
    assert ("김민수" in resumed.model_system_prompt) is (source == "chat")


def test_no_run_identity_still_means_a_fixed_trigger_owner() -> None:
    subject = subject_for_agent(_agent(AGENT_IDENTITY_FIXED), unit_context(RUNNER), None)
    assert subject.principal.run_source == "TRIGGER"
    assert subject.account_user_id == OWNER


@pytest.mark.parametrize("path", ["agent_builder", "assistant_edit", "workflow_editor"])
async def test_a_dedicated_graph_without_children_needs_no_child_identity(
    db: AsyncSession, path: str
) -> None:
    owner = await seed_graph(db)
    agent = await chat_service.get_agent_with_tools(db, owner.agent_id, owner.context)
    assert agent is not None
    cfg = AgentConfig(
        org_context=owner.context,
        provider="openai",
        model_name="test",
        api_key=None,
        base_url=None,
        system_prompt="test",
        tools_config=[],
        thread_id=str(owner.conversation_ids[0]),
        run_path=path,
    )
    assert await build_subagents_config(agent, db=db, parent_cfg=cfg, is_trigger_mode=False) == (
        [],
        {},
    )
    assert (
        await resolve_prepared_children(
            db,
            agent,
            cfg,
            _runtime_preparation_bindings(),
            is_trigger_mode=False,
            write_policy=memory_write_policy_in,
        )
        == PreparedChildren()
    )


@pytest.mark.parametrize(
    ("path", "trigger_mode", "expected"),
    [
        ("chat", False, AgentRunSource.CHAT),
        ("chat", True, AgentRunSource.TRIGGER),
        ("trigger", False, AgentRunSource.TRIGGER),
        ("workflow", True, AgentRunSource.WORKFLOW),
        ("api", False, AgentRunSource.CHANNEL),
        ("api", True, AgentRunSource.CHANNEL),
        ("channel", False, AgentRunSource.CHANNEL),
        ("subagent", False, AgentRunSource.SUBAGENT),
    ],
)
def test_child_preparation_keeps_the_parent_source(
    path: str, trigger_mode: bool, expected: AgentRunSource
) -> None:
    cfg = _source_config(path)
    assert _child_source(cfg, is_trigger_mode=trigger_mode) is expected


@pytest.mark.parametrize("invalid", ["room", "CHAT", "", None])
def test_unknown_values_cannot_produce_an_execution_or_credential_subject(
    invalid: str | None,
) -> None:
    with pytest.raises(AgentIdentityError):
        _source_to_agent_run_source(cast(Any, invalid))
    for trigger_mode in (False, True):
        with pytest.raises(AgentIdentityError):
            _child_source(_source_config(cast(Any, invalid)), is_trigger_mode=trigger_mode)
    with pytest.raises(AgentIdentityError):
        _identity(AGENT_IDENTITY_FIXED, cast(Any, invalid))
    malformed = replace(_identity(AGENT_IDENTITY_FIXED, AgentRunSource.CHAT), source=invalid)
    with pytest.raises(AgentIdentityError):
        subject_for_agent(_agent(AGENT_IDENTITY_FIXED), unit_context(RUNNER), malformed)


async def test_unknown_invocation_refuses_to_prepare_an_agent(db: AsyncSession) -> None:
    owner = await seed_graph(db)
    agent = await chat_service.get_agent_with_tools(db, owner.agent_id, owner.context)
    assert agent is not None
    with pytest.raises(AgentIdentityError):
        await build_agent_config_for_loaded_agent(
            db,
            agent,
            context=owner.context,
            thread_id=str(owner.conversation_ids[0]),
            principal=AgentInvocationPrincipal(owner.context.user_id, owner.context.user_id),
            source=cast(Any, "unknown"),
        )
