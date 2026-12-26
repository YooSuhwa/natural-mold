"""Tool connection card, stage 5, subagents (5-A2): with the card flag on, the subagents of a
private chat run get the ``refuse`` connection guard in every authz mode, so a connection
problem a subagent meets in the run (the server's 401 after an approved call, a provider's
401) reaches the parent run, and the parent's answer shows it as a skipped tool.

Whether the children get it is fixed on the run, like the root's guard: recovery keeps the
first answer, a resume takes its parent's, a run prepared before the pin keeps the flag-off
rule. The card's guard is not part of the managed child's recovery pin, so the parent's
recovery digest does not change with the flag. Runs nobody watches (triggers, the Agent API)
keep their subagents as before.

Real ``ConversationRun`` rows, the real ``build_subagents_config`` and preparation entry
point; only the chat model, the child's tool configuration and the transports are replaced.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agent_runtime import mcp_auth_context, mcp_cache
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.delegated_child_control import task_lifecycles
from app.agent_runtime.runtime.connection_guard import ConnectionGuardMiddleware
from app.agent_runtime.runtime.connection_guard_items import watch_refused_connections
from app.agent_runtime.runtime.usage_guard import UsageLimitGuardMiddleware
from app.agent_runtime.runtime_config import AgentConfig, RuntimeComponents
from app.agent_runtime.subagents import build_subagents_config
from app.authz.runtime_access_planner import runtime_access_enforced
from app.chat_recovery.fence import RunFence, claim_run_owner, lock_run_fence
from app.chat_recovery.identity import (
    pin_recovery_digest,
    recovery_pin_matches,
    recovery_runtime_digest,
)
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.services import chat_service, conversation_run_service, conversation_run_worker
from app.services.conversation_run_creation import create_run
from tests.authz.f07_support import FakeToolModel
from tests.authz.f12_mock_mcp import MockMcpServer, mcp_config, status
from tests.authz.p14_mock_gmail import MAIL, MockGmail, bind_gmail, gmail_credential, gmail_values
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_connection_guard_pin_p4 import _metadata, _prepare, _recover, _resume_run
from tests.test_connection_subagent_refusals_p19 import _interrupting, _shown_under

CHILD_PIN = "subagent_connection_guard_installed"
SERVER_ID = "11111111-1111-1111-1111-111111111111"
TOOL_ID = "22222222-2222-2222-2222-222222222222"
POST = {"id": "call-post", "name": "post_message", "args": {"text": "hi"}, "type": "tool_call"}
SEND = {"id": "call-send", "name": "gmail_send", "args": {}, "type": "tool_call"}
APPROVE = Command(resume={"decisions": [{"type": "approve"}]})
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(builder, "_DATA_DIR", tmp_path)
    for target in (
        "app.agent_runtime.runtime.connection_guard_policy.async_session",
        "app.agent_runtime.mcp_auth_context.async_session",
        "app.agent_runtime.runtime.usage_guard.async_session",
        "app.database.async_session",
    ):
        monkeypatch.setattr(target, TestSession)
    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [_model()])
    monkeypatch.setattr(
        "app.agent_runtime.subagents.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="test-only"),
    )
    monkeypatch.setattr(
        "app.agent_runtime.subagents.child_instructions_allowed", AsyncMock(return_value=False)
    )
    _child_tools(monkeypatch, [])
    mcp_auth_context._BUDGETS.clear()


def _model(*responses: BaseMessage) -> FakeToolModel:
    return FakeToolModel(responses=list(responses or [AIMessage(content="done")]))


def _calls(call: dict[str, Any]) -> AIMessage:
    return AIMessage(content="", tool_calls=[call])


def _child_tools(monkeypatch: pytest.MonkeyPatch, tools: list[dict[str, Any]]) -> None:
    """What ``build_tools_config`` gives the child agent."""

    async def build(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(tool) for tool in tools]

    monkeypatch.setattr(chat_service, "build_tools_config", build)


async def _family() -> tuple[uuid.UUID, uuid.UUID, Agent]:
    """A conversation whose agent delegates to one child agent of the same owner."""
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        parent = await db.get_one(Agent, conversation.agent_id)
        child = Agent(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            name="Researcher",
            system_prompt="research",
            model_id=parent.model_id,
        )
        db.add(child)
        await db.flush()
        db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id, position=0))
        await db.commit()
        return conversation_id, parent.id, child


async def _children(
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    *,
    is_trigger_mode: bool = False,
    **fields: Any,
) -> AgentConfig:
    """The parent's config with its children built the way a run resolves them."""
    cfg = AgentConfig(
        provider="openai",
        model_name="fixture",
        api_key="test-only",
        base_url=None,
        system_prompt="Fixture",
        tools_config=[],
        thread_id=str(conversation_id),
        agent_id=str(agent_id),
        user_id=str(TEST_USER_ID),
        org_context=unit_context(TEST_USER_ID),
        **fields,
    )
    async with TestSession() as db:
        parent = await db.get_one(Agent, agent_id)
        cfg.subagents_config, cfg.subagent_display_names = await build_subagents_config(
            parent, db=db, parent_cfg=cfg, is_trigger_mode=is_trigger_mode
        )
    return cfg


async def _running(conversation_id: uuid.UUID, agent_id: uuid.UUID) -> RunFence:
    """A real chat run claimed by a worker (fence generation 1)."""
    async with TestSession() as db:
        run = await create_run(
            db,
            conversation_id=conversation_id,
            agent_id=agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="delegate",
        )
        run.status = "running"
        fence = claim_run_owner(run, "worker-a")
        await db.commit()
    return fence


def _spec(cfg: AgentConfig) -> dict[str, Any]:
    (spec,) = cfg.subagents_config or []
    return spec


def _guards(cfg: AgentConfig) -> list[ConnectionGuardMiddleware]:
    middleware = _spec(cfg).get("middleware", ())
    return [m for m in middleware if isinstance(m, ConnectionGuardMiddleware)]


def _names(cfg: AgentConfig) -> list[str]:
    return [type(m).__qualname__ for m in _spec(cfg).get("middleware", ())]


def _delegate(child: Agent) -> AIMessage:
    task = {
        "id": "call-task",
        "name": "task",
        "args": {"description": "Post hi to the team", "subagent_type": child.runtime_name},
        "type": "tool_call",
    }
    return AIMessage(content="", tool_calls=[task])


def _graph(model: FakeToolModel, components: RuntimeComponents, cfg: AgentConfig) -> Any:
    return builder.build_agent(
        model,
        components.tools,
        components.system_prompt,
        middleware=components.middleware,
        interrupt_on=components.interrupt_on,
        checkpointer=MemorySaver(),
        subagents=cfg.subagents_config,
    )


def _mcp(conversation_id: uuid.UUID) -> dict[str, Any]:
    return mcp_config(
        conversation_id=str(conversation_id),
        tenant_id=str(TEST_TENANT_ID),
        org_id=str(TEST_ORG_ID),
        user_id=str(TEST_USER_ID),
        credential_subject_user_id=str(TEST_USER_ID),
    )


async def _queued(
    conversation_id: uuid.UUID, agent_id: uuid.UUID, *, resumes: uuid.UUID | None = None
) -> uuid.UUID:
    async with TestSession() as db:
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat" if resumes is None else "resume",
            input_preview="delegate",
            parent_run_id=resumes,
            interrupt_id=None if resumes is None else "hitl-1",
            allow_legacy_resume=resumes is not None,
        )
        await db.commit()
        return run.id


Turn = Callable[[AgentConfig, str], Awaitable[None]]


async def _execute(
    run_id: uuid.UUID, conversation_id: uuid.UUID, cfg: AgentConfig, turn: Turn
) -> ConversationRun:
    """The worker runs ``run_id`` with an executor that prepares and runs the graph."""

    async def executor(cfg: AgentConfig, *_args: Any, **_kwargs: Any) -> AsyncGenerator[str]:
        await turn(cfg, str(run_id))
        if False:
            yield ""

    user = CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test User")
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="subagent-guard")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=cfg,
        user=user,
        input_payload={"content": "delegate"},
        moldy_source="chat",
        executor_fn=executor,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task
    async with TestSession() as db:
        return await db.get_one(ConversationRun, run_id, populate_existing=True)


async def test_a_subagents_mcp_401_after_its_approval_shows_under_the_resumed_parents_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reported case: legacy authz, no plan rule for the child; the child's call is
    approved, the server refuses the token, and the resumed parent answers."""
    assert not runtime_access_enforced()
    conversation_id, agent_id, child = await _family()
    server = MockMcpServer(call=status(401))
    server.install(monkeypatch)
    await mcp_cache.clear_mcp_tool_cache()
    _child_tools(monkeypatch, [_mcp(conversation_id)])
    model = _model(
        _delegate(child),
        _calls(POST),
        AIMessage(content="The server refused the connection."),
        AIMessage(content="final answer"),
    )
    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
    saver, results = MemorySaver(), []

    def turn(value: Any) -> Turn:
        async def run(cfg: AgentConfig, run_id: str) -> None:
            components = await builder._prepare_runtime_components(
                cfg,
                is_trigger_mode=False,
                include_ask_user=True,
                include_agent_memory_file=True,
                run_id=run_id,
            )
            graph = builder.build_agent(
                model,
                components.tools,
                components.system_prompt,
                middleware=components.middleware,
                interrupt_on=components.interrupt_on,
                checkpointer=saver,
                subagents=cfg.subagents_config,
            )
            config = {"configurable": {"thread_id": str(conversation_id), "moldy_run_id": run_id}}
            results.append(await graph.ainvoke(value, config))

        return run

    _interrupting(monkeypatch, True)
    first_id = await _queued(conversation_id, agent_id)
    first_cfg = await _children(conversation_id, agent_id)
    first = await _execute(
        first_id, conversation_id, first_cfg, turn({"messages": [HumanMessage("delegate")]})
    )
    assert first.status == "interrupted"
    (approval,) = results[0]["__interrupt__"]
    assert [a["name"] for a in approval.value["action_requests"]] == ["post_message"]
    assert server.calls("tools/call") == 0

    _interrupting(monkeypatch, False)
    resume_id = await _queued(conversation_id, agent_id, resumes=first_id)
    resume_cfg = await _children(conversation_id, agent_id)
    resumed = await _execute(resume_id, conversation_id, resume_cfg, turn(APPROVE))

    assert resumed.status == "completed"
    assert server.calls("tools/call") == 1
    assert results[1]["messages"][-1].content == "final answer"
    shown = await _shown_under(
        conversation_id,
        [(first_id, "assistant", "Let me ask the researcher."), (resume_id, "assistant", "final")],
    )
    assert shown == {"m-1": [("post_message",)]}
    (item,) = (resumed.metadata_json or {})[requirements.SKIPPED_KEY]
    assert (item["resource"]["type"], item["resource"]["id"]) == ("mcp_server", SERVER_ID)
    assert (item["reason"], item["phase"], item["required"], item["fixable_by"]) == (
        "expired",
        "in_run",
        False,
        "me",
    )
    assert (first.metadata_json or {}).get(CHILD_PIN) is True
    assert (resumed.metadata_json or {}).get(CHILD_PIN) is True


async def _delegated_401(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AgentConfig, list[str], RunFence, list[dict[str, Any]], dict[str, Any]]:
    """A fenced parent run whose child gets the MCP server's 401 after its approved call,
    run under a watching parent: ``(config, child middleware before the root's
    preparation, fence, requirements the parent got, parent's final state)``."""
    conversation_id, agent_id, child = await _family()
    MockMcpServer(call=status(401)).install(monkeypatch)
    await mcp_cache.clear_mcp_tool_cache()
    _child_tools(monkeypatch, [_mcp(conversation_id)])
    model = _model(
        _delegate(child),
        _calls(POST),
        AIMessage(content="The server refused the connection."),
        AIMessage(content="final answer"),
    )
    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
    fence = await _running(conversation_id, agent_id)
    cfg = await _children(conversation_id, agent_id)
    built = _names(cfg)
    graph = _graph(model, await _prepare(monkeypatch, cfg, fence, model), cfg)
    config = {"configurable": {"thread_id": str(uuid.uuid4()), "moldy_run_id": str(fence.run_id)}}
    seen: list[dict[str, Any]] = []
    with watch_refused_connections(seen):
        asked = await graph.ainvoke({"messages": [HumanMessage("delegate")]}, config)
        assert "__interrupt__" in asked
        result = await graph.ainvoke(APPROVE, config)
    return cfg, built, fence, seen, result


async def test_with_the_card_flag_off_a_subagent_keeps_its_middleware_and_no_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)

    cfg, built, fence, seen, result = await _delegated_401(monkeypatch)

    assert _guards(cfg) == [] and _names(cfg) == built
    assert seen == []
    assert result["messages"][-1].content == "final answer"
    assert (await _metadata(fence)).get(CHILD_PIN) is False


async def test_with_the_card_flag_on_the_fenced_parent_gets_the_subagents_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, built, fence, seen, result = await _delegated_401(monkeypatch)

    assert [(req["resource"]["type"], req["resource"]["id"]) for req in seen] == [
        ("mcp_server", SERVER_ID)
    ]
    (req,) = seen
    assert (req["tool_names"], req["phase"], req["required"]) == (["post_message"], "in_run", False)
    assert result["messages"][-1].content == "final answer"
    (guard,) = _guards(cfg)
    assert guard.policy.mode == "refuse"
    assert guard.policy.resources["post_message"] == ("mcp_server", SERVER_ID)
    assert _names(cfg) == [*built, "ConnectionGuardMiddleware"]
    assert (await _metadata(fence)).get(CHILD_PIN) is True


def _gmail(agent_id: uuid.UUID, credential_id: uuid.UUID) -> dict[str, Any]:
    """A Gmail send tool on the requester's own credential, as ``build_tools_config``
    emits a registry tool."""
    return {
        "tool_id": TOOL_ID,
        "definition_key": "gmail_send",
        "name": "gmail_send",
        "description": "Send an email",
        "parameters": dict(MAIL),
        "org_id": str(TEST_ORG_ID),
        "scope_user_id": str(TEST_USER_ID),
        "credentials": gmail_values("old-token"),
        "credential_id": str(credential_id),
        "credential_destination": {"allowed_hosts": ["gmail.googleapis.com"], "empty_ok": False},
        "user_id": str(TEST_USER_ID),
        "tenant_id": str(TEST_TENANT_ID),
        "agent_id": str(agent_id),
        "credential_subject_user_id": str(TEST_USER_ID),
    }


async def test_a_subagents_provider_401_reaches_the_watching_parent_with_the_runtime_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", True)
    conversation_id, agent_id, child = await _family()
    async with TestSession() as db:
        credential_id = (await gmail_credential(db, TEST_USER_ID, "old-token")).id
        await bind_gmail(db, uuid.UUID(TOOL_ID), child.id, credential_id)
    gmail = MockGmail(accepted="new-token")
    gmail.install(monkeypatch)
    _child_tools(monkeypatch, [_gmail(child.id, credential_id)])
    model = _model(
        _delegate(child),
        _calls(SEND),
        AIMessage(content="The mail was not sent."),
        AIMessage(content="final answer"),
    )
    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
    fence = await _running(conversation_id, agent_id)
    cfg = await _children(conversation_id, agent_id)
    graph = _graph(model, await _prepare(monkeypatch, cfg, fence, model), cfg)
    from tests.tool_gateway.test_grant_graph import _resume

    config = {
        "configurable": {
            "thread_id": str(uuid.uuid4()),
            "moldy_run_id": str(fence.run_id),
            "moldy_tenant_id": str(TEST_TENANT_ID),
        }
    }
    seen: list[dict[str, Any]] = []
    with watch_refused_connections(seen):
        asked = await graph.ainvoke(
            {"messages": [HumanMessage("delegate")]}, config, durability="sync"
        )
        (approval,) = asked["__interrupt__"]
        assert [a["name"] for a in approval.value["action_requests"]] == ["gmail_send"]
        async with TestSession() as db:
            original = await db.get_one(ConversationRun, fence.run_id)
            resumed, command = await _resume(db, original, approval)
            config["configurable"]["moldy_run_id"] = str(resumed.id)
        result = await graph.ainvoke(command, config, durability="sync")

    assert result["messages"][-1].content == "final answer"
    assert gmail.tokens == ["old-token"]
    (req,) = seen
    assert (req["resource"]["type"], req["resource"]["id"]) == ("tool", TOOL_ID)
    assert (req["tool_names"], req["fixable_by"], req["connect"]["kind"]) == (
        ["gmail_send"],
        "me",
        "oauth",
    )
    async with TestSession() as db:
        credential = await db.get_one(Credential, credential_id, populate_existing=True)
        assert credential.status == "auth_needed"


@pytest.mark.parametrize("first_flag", [True, False])
async def test_a_recovered_run_keeps_its_childrens_first_answer_after_the_flag_changed(
    monkeypatch: pytest.MonkeyPatch, first_flag: bool
) -> None:
    conversation_id, agent_id, _child = await _family()
    first = await _running(conversation_id, agent_id)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", first_flag)
    before = await _children(conversation_id, agent_id)
    await _prepare(monkeypatch, before, first, _model())
    assert len(_guards(before)) == (1 if first_flag else 0)
    assert (await _metadata(first)).get(CHILD_PIN) is first_flag

    second = await _recover(first)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", not first_flag)
    after = await _children(conversation_id, agent_id)
    await _prepare(monkeypatch, after, second, _model())

    assert _names(after) == _names(before)
    assert (await _metadata(second)).get(CHILD_PIN) is first_flag


@pytest.mark.parametrize("claimed", [True, False], ids=["fenced", "unfenced"])
@pytest.mark.parametrize("first_flag", [True, False])
async def test_a_resume_after_the_flag_changed_takes_its_parents_children_answer(
    monkeypatch: pytest.MonkeyPatch, first_flag: bool, claimed: bool
) -> None:
    conversation_id, agent_id, _child = await _family()
    first = await _running(conversation_id, agent_id)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", first_flag)
    parent = await _children(conversation_id, agent_id)
    await _prepare(monkeypatch, parent, first, _model())

    resumed = await _resume_run(first, claimed=claimed)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", not first_flag)
    child = await _children(conversation_id, agent_id)
    await _prepare(monkeypatch, child, resumed, _model())

    assert _names(child) == _names(parent)
    assert (await _metadata(resumed)).get(CHILD_PIN) is first_flag


async def test_a_recovered_run_prepared_before_the_childrens_pin_keeps_the_flag_off_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, agent_id, _child = await _family()
    first = await _running(conversation_id, agent_id)
    await _prepare(monkeypatch, await _children(conversation_id, agent_id), first, _model())
    async with TestSession() as db:
        run = await lock_run_fence(db, first)
        metadata = dict(run.metadata_json or {})
        metadata.pop(CHILD_PIN, None)
        run.metadata_json = metadata
        await db.commit()

    second = await _recover(first)
    after = await _children(conversation_id, agent_id)
    await _prepare(monkeypatch, after, second, _model())

    assert _guards(after) == []
    assert (await _metadata(second)).get(CHILD_PIN) is False


@pytest.mark.parametrize("claimed", [True, False], ids=["fenced", "unfenced"])
async def test_the_resume_of_a_run_prepared_before_the_childrens_pin_keeps_the_flag_off_rule(
    monkeypatch: pytest.MonkeyPatch, claimed: bool
) -> None:
    conversation_id, agent_id, _child = await _family()
    first = await _running(conversation_id, agent_id)
    resumed = await _resume_run(first, claimed=claimed)

    after = await _children(conversation_id, agent_id)
    await _prepare(monkeypatch, after, resumed, _model())

    assert _guards(after) == []
    assert (await _metadata(resumed)).get(CHILD_PIN) is False


async def test_the_managed_child_pin_and_the_parents_recovery_digest_ignore_the_card_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run is pinned (configured digest) with the flag on and its children get the
    card's guard; a takeover after the flag went off rebuilds the same child pin and
    digest, so it continues, and the children keep the guard."""
    monkeypatch.setattr(
        "app.agent_runtime.subagents.child_instructions_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.agent_runtime.subagents.resolved_llm_credential_id", lambda: "model-credential"
    )
    monkeypatch.setattr("app.agent_runtime.subagents.resolved_llm_credential_version", lambda: 1)
    conversation_id, agent_id, child = await _family()
    async with TestSession() as db:
        model_id = (await db.get_one(Agent, agent_id)).model_id
    pinnable = {
        "model_id": str(model_id),
        "resolved_model_credential_id": "model-credential",
        "guardrail_resolved": True,
    }

    def pins(cfg: AgentConfig) -> tuple[str | None, str | None]:
        (target,) = task_lifecycles(cfg.subagents_config).values()
        return target.recovery_pin, recovery_runtime_digest(cfg, version=2)

    first = await _running(conversation_id, agent_id)
    on = await _children(conversation_id, agent_id, **pinnable)
    child_pin, digest = pins(on)
    assert child_pin and digest
    async with TestSession() as db:
        run = await lock_run_fence(db, first)
        assert pin_recovery_digest(run, on)
        await db.commit()
    await _prepare(monkeypatch, on, first, _model())
    assert len(_guards(on)) == 1
    assert pins(on) == (child_pin, digest)

    second = await _recover(first)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    off = await _children(conversation_id, agent_id, **pinnable)

    assert pins(off) == (child_pin, digest)
    async with TestSession() as db:
        assert recovery_pin_matches(await db.get_one(ConversationRun, first.run_id), off)
    await _prepare(monkeypatch, off, second, _model())
    assert _names(off) == _names(on)
    assert task_lifecycles(off.subagents_config)[child.runtime_name].recovery_pin == child_pin


def _enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard.runtime_access_enforced", lambda: True
    )


@pytest.mark.parametrize("card", [True, False])
async def test_an_enforced_subagent_keeps_its_one_plan_guard(
    monkeypatch: pytest.MonkeyPatch, card: bool
) -> None:
    """Enforced authz already gives the subagent the plan's guard: the card adds no second
    one, which the graph would refuse as duplicate middleware."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", card)
    _enforced(monkeypatch)
    conversation_id, agent_id, _child = await _family()
    first = await _running(conversation_id, agent_id)
    cfg = await _children(conversation_id, agent_id)
    (planned,) = _guards(cfg)
    built = _names(cfg)

    components = await _prepare(monkeypatch, cfg, first, _model())

    assert _guards(cfg) == [planned] and _names(cfg) == built
    assert _graph(_model(), components, cfg) is not None
    assert (await _metadata(first)).get(CHILD_PIN) is card


async def test_the_cards_guard_sits_where_the_plans_guard_does_before_the_spend_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def spend_checked(middleware: list[Any], cfg: AgentConfig) -> list[Any]:
        if cfg.run_path != "subagent":
            return middleware
        return [*middleware, UsageLimitGuardMiddleware(cast(Any, None))]

    monkeypatch.setattr("app.agent_runtime.runtime_preparation.with_usage_guard", spend_checked)
    conversation_id, agent_id, _child = await _family()
    first = await _running(conversation_id, agent_id)
    legacy = await _children(conversation_id, agent_id)
    await _prepare(monkeypatch, legacy, first, _model())
    _enforced(monkeypatch)
    enforced = await _children(conversation_id, agent_id)

    assert _names(legacy)[-2:] == ["ConnectionGuardMiddleware", "UsageLimitGuardMiddleware"]
    assert _names(legacy) == _names(enforced)


@pytest.mark.parametrize("parent", ["trigger", "api"])
async def test_subagents_of_runs_nobody_watches_stay_as_before(
    monkeypatch: pytest.MonkeyPatch, parent: str
) -> None:
    conversation_id, agent_id, _child = await _family()
    fields: dict[str, Any] = {
        "trigger": {"is_trigger_mode": True},
        "api": {"run_path": "api"},
    }[parent]
    cfg = await _children(conversation_id, agent_id, **fields)
    built = _names(cfg)

    if parent == "api":
        first = await _running(conversation_id, agent_id)
        await _prepare(monkeypatch, cfg, first, _model())
        assert CHILD_PIN not in await _metadata(first)
    assert _guards(cfg) == [] and _names(cfg) == built
    assert not any(isinstance(value, ConnectionGuardMiddleware) for value in _spec(cfg).values())
