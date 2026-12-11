"""Tool connection card, step 1-6: the connection guard on every root run, pinned per run.

1-A10: with the card flag on, a user-facing root run gets the connection guard even in
the legacy authz mode (run types not enforced) and without an access plan, so an in-run
MCP 401 becomes one ``auth_required`` interrupt instead of a plain tool error.

1-A29: whether the guard is installed is decided once, at the run's first preparation
(fence generation 1), and kept on the run. A recovery generation prepared after the flag
changed keeps the first answer, so the prepared middleware list (pinned by recovery)
does not change and recovery does not stop with ``recovery_policy_changed``. A run
first prepared before the pin existed (generation > 1, no pin) keeps the flag-off rule.

The runs are real ``ConversationRun`` rows claimed with the real fence helpers; the
components come from the real preparation entry point
(``runtime_component_builder._prepare_runtime_components``) with only the chat model
and the MCP transport replaced.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agent_runtime import mcp_auth_context, mcp_cache
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.runtime.connection_guard import (
    GUARD_PIN_KEY,
    ConnectionGuardMiddleware,
    with_connection_guard,
)
from app.agent_runtime.runtime_config import AgentConfig, RuntimeComponents
from app.authz.runtime_access_planner import runtime_access_enforced
from app.chat_recovery.fence import (
    RunFence,
    claim_run_owner,
    lock_run_fence,
    run_fence_scope,
)
from app.chat_recovery.identity import PREPARATION_DIGEST
from app.config import settings
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_creation import create_run
from tests.authz.f07_support import FakeToolModel
from tests.authz.f12_mock_mcp import MockMcpServer, mcp_config, status
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

SERVER_ID = "11111111-1111-1111-1111-111111111111"
CALL = {"id": "call-1", "name": "post_message", "args": {"text": "hi"}, "type": "tool_call"}
APPROVE = Command(resume={"decisions": [{"type": "approve"}]})
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(builder, "_DATA_DIR", tmp_path)
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard_policy.async_session", TestSession
    )
    # Memory policy and usage limits read the run's company from the test database.
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    mcp_auth_context._BUDGETS.clear()


def _model(*responses: BaseMessage) -> FakeToolModel:
    return FakeToolModel(responses=list(responses or [AIMessage(content="done")]))


async def _running_run() -> tuple[str, str, RunFence]:
    """A real chat run claimed by a worker: ``(conversation id, agent id, generation 1)``."""
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        assert conversation.agent_id is not None
        run = await create_run(
            db,
            conversation_id=conversation_id,
            agent_id=conversation.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="hi",
        )
        run.status = "running"
        fence = claim_run_owner(run, "worker-a")
        await db.commit()
    assert fence.generation == 1
    return str(conversation_id), str(conversation.agent_id), fence


async def _recover(fence: RunFence) -> RunFence:
    """Another worker takes the running run over (the next recovery generation)."""
    async with TestSession() as db:
        row = await lock_run_fence(db, fence)
        replacement = claim_run_owner(row, "worker-b")
        await db.commit()
    assert replacement.generation == fence.generation + 1
    return replacement


async def _metadata(fence: RunFence | uuid.UUID) -> dict[str, Any]:
    run_id = fence.run_id if isinstance(fence, RunFence) else fence
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, run_id, populate_existing=True)
        return dict(run.metadata_json or {})


def _cfg(conversation_id: str, agent_id: str, tools: list[dict[str, Any]]) -> AgentConfig:
    return AgentConfig(
        provider="openai",
        model_name="fixture",
        api_key=None,
        base_url=None,
        system_prompt="Fixture",
        tools_config=tools,
        thread_id=conversation_id,
        agent_id=agent_id,
        user_id=str(TEST_USER_ID),
        org_context=unit_context(TEST_USER_ID),
    )


async def _prepare(
    monkeypatch: pytest.MonkeyPatch,
    cfg: AgentConfig,
    fence: RunFence | uuid.UUID,
    model: FakeToolModel,
) -> RuntimeComponents:
    """The root chat preparation of this generation (what ``_prepare_agent`` runs); a bare
    run id is a run no worker claimed (no fence), as a plain chat resume runs."""
    monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
    claimed = fence if isinstance(fence, RunFence) else None
    run_id = fence.run_id if isinstance(fence, RunFence) else fence
    with run_fence_scope(claimed):
        return await builder._prepare_runtime_components(
            cfg,
            is_trigger_mode=False,
            include_ask_user=True,
            include_agent_memory_file=True,
            run_id=str(run_id),
        )


def _guards(components: RuntimeComponents) -> list[ConnectionGuardMiddleware]:
    return [m for m in components.middleware if isinstance(m, ConnectionGuardMiddleware)]


def _names(components: RuntimeComponents) -> list[str]:
    return [f"{type(m).__module__}.{type(m).__qualname__}" for m in components.middleware]


# 1-A10 -----------------------------------------------------------------------------------


async def test_a_legacy_run_without_a_plan_gets_the_guard_and_a_401_asks_to_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not runtime_access_enforced()
    conversation_id, agent_id, fence = await _running_run()
    server = MockMcpServer(call=status(401))
    server.install(monkeypatch)
    await mcp_cache.clear_mcp_tool_cache()
    mcp = mcp_config(
        conversation_id=conversation_id,
        tenant_id=str(TEST_TENANT_ID),
        org_id=str(TEST_ORG_ID),
        user_id=str(TEST_USER_ID),
        credential_subject_user_id=str(TEST_USER_ID),
    )
    cfg = _cfg(conversation_id, agent_id, [mcp])
    assert cfg.access_plan is None
    model = _model(AIMessage(content="", tool_calls=[CALL]), AIMessage(content="done"))

    components = await _prepare(monkeypatch, cfg, fence, model)

    (guard,) = _guards(components)
    assert guard.policy.mode == "interrupt"
    assert guard.policy.resources["post_message"] == ("mcp_server", SERVER_ID)
    assert (await _metadata(fence))[GUARD_PIN_KEY] is True
    graph = builder.build_agent(
        model,
        components.tools,
        components.system_prompt,
        middleware=components.middleware,
        interrupt_on=components.interrupt_on,
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    asked = await graph.ainvoke({"messages": [HumanMessage("post hi")]}, config)
    (approval,) = asked["__interrupt__"]
    assert [a["name"] for a in approval.value["action_requests"]] == ["post_message"]
    assert server.calls("tools/call") == 0
    result = await graph.ainvoke(APPROVE, config)

    assert server.calls("tools/call") == 1
    (pending,) = result["__interrupt__"]
    assert pending.value["type"] == "auth_required"
    (item,) = pending.value["items"]
    assert (item["resource_type"], item["resource_id"]) == ("mcp_server", SERVER_ID)
    assert item["tool_names"] == ["post_message"] and item["fixable_by"] == "me"
    assert not any(isinstance(m, AIMessage) and m.content == "done" for m in result["messages"])
    assert [m.tool_call_id for m in result["messages"] if isinstance(m, ToolMessage)] == ["call-1"]


def test_without_a_plan_only_the_root_graph_gets_the_guard_with_the_flag_on() -> None:
    cfg = _cfg(str(uuid.uuid4()), str(uuid.uuid4()), [])
    assert not runtime_access_enforced()
    (guard,) = with_connection_guard([], cfg, [], mode="interrupt")
    assert isinstance(guard, ConnectionGuardMiddleware)
    assert with_connection_guard([], cfg, [], mode="refuse") == []


# 1-A29 -----------------------------------------------------------------------------------


async def test_a_run_first_prepared_with_the_flag_off_keeps_the_guard_out_after_it_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, agent_id, first = await _running_run()
    cfg = _cfg(conversation_id, agent_id, [])
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    before = await _prepare(monkeypatch, cfg, first, _model())
    assert _guards(before) == []
    stored = await _metadata(first)
    assert stored[GUARD_PIN_KEY] is False and stored[PREPARATION_DIGEST]

    second = await _recover(first)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    after = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), second, _model())

    assert _guards(after) == []
    assert _names(after) == _names(before)
    assert (await _metadata(second)) == stored


async def test_a_run_first_prepared_with_the_flag_on_keeps_the_guard_after_it_goes_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, agent_id, first = await _running_run()
    before = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), first, _model())
    assert len(_guards(before)) == 1
    stored = await _metadata(first)
    assert stored[GUARD_PIN_KEY] is True

    second = await _recover(first)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    after = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), second, _model())

    assert len(_guards(after)) == 1
    assert _names(after) == _names(before)
    assert (await _metadata(second)) == stored


async def test_a_recovered_run_without_a_pin_keeps_the_flag_off_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prepared before the pin existed: generation 1 stored only its preparation digest."""
    conversation_id, agent_id, first = await _running_run()
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), first, _model())
    async with TestSession() as db:
        run = await lock_run_fence(db, first)
        legacy = {k: v for k, v in (run.metadata_json or {}).items() if k != GUARD_PIN_KEY}
        run.metadata_json = legacy
        await db.commit()

    second = await _recover(first)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    after = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), second, _model())

    assert _guards(after) == []
    assert (await _metadata(second))[GUARD_PIN_KEY] is False


async def _resume_run(parent: RunFence, *, claimed: bool = True) -> RunFence | uuid.UUID:
    """The resume run of ``parent`` (an approval answered later), claimed by a worker or
    (``claimed=False``) run without a fence, as a plain chat resume is."""
    async with TestSession() as db:
        row = await db.get_one(ConversationRun, parent.run_id)
        row.status, row.is_active = "interrupted", False
        assert row.agent_id is not None
        await db.flush()
        run = await create_run(
            db,
            conversation_id=row.conversation_id,
            agent_id=row.agent_id,
            context=unit_context(TEST_USER_ID),
            source="resume",
            input_preview=None,
            parent_run_id=row.id,
            allow_legacy_resume=True,
        )
        run.status = "running"
        if not claimed:
            await db.commit()
            return run.id
        fence = claim_run_owner(run, "worker-c")
        await db.commit()
    assert fence.generation == 1
    return fence


@pytest.mark.parametrize("claimed", [True, False], ids=["fenced", "unfenced"])
@pytest.mark.parametrize("first_flag", [False, True])
async def test_a_resume_after_the_flag_changed_answers_the_pending_approval_once(
    monkeypatch: pytest.MonkeyPatch, first_flag: bool, claimed: bool
) -> None:
    """The saved approval sits on the node of the parent's graph; the resume run takes the
    parent's pin, so the approve reaches it and the tool runs once (no second ask, no
    dropped answer)."""
    conversation_id, agent_id, first = await _running_run()
    server = MockMcpServer()
    server.install(monkeypatch)
    await mcp_cache.clear_mcp_tool_cache()
    mcp = mcp_config(
        conversation_id=conversation_id,
        tenant_id=str(TEST_TENANT_ID),
        org_id=str(TEST_ORG_ID),
        user_id=str(TEST_USER_ID),
        credential_subject_user_id=str(TEST_USER_ID),
    )
    saver = MemorySaver()
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    async def graph(
        fence: RunFence | uuid.UUID, model: FakeToolModel
    ) -> tuple[Any, RuntimeComponents]:
        components = await _prepare(
            monkeypatch, _cfg(conversation_id, agent_id, [mcp]), fence, model
        )
        built = builder.build_agent(
            model,
            components.tools,
            components.system_prompt,
            middleware=components.middleware,
            interrupt_on=components.interrupt_on,
            checkpointer=saver,
        )
        return built, components

    monkeypatch.setattr(settings, "tool_connection_card_enabled", first_flag)
    parent_graph, parent = await graph(first, _model(AIMessage(content="", tool_calls=[CALL])))
    asked = await parent_graph.ainvoke({"messages": [HumanMessage("post hi")]}, config)
    (approval,) = asked["__interrupt__"]
    assert [a["name"] for a in approval.value["action_requests"]] == ["post_message"]
    assert (await _metadata(first))[GUARD_PIN_KEY] is first_flag

    resumed = await _resume_run(first, claimed=claimed)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", not first_flag)
    resume_graph, child = await graph(resumed, _model(AIMessage(content="done")))
    result = await resume_graph.ainvoke(APPROVE, config)

    assert (await _metadata(resumed))[GUARD_PIN_KEY] is first_flag
    assert _names(child) == _names(parent)
    assert "__interrupt__" not in result
    assert server.calls("tools/call") == 1
    assert [m.tool_call_id for m in result["messages"] if isinstance(m, ToolMessage)] == ["call-1"]
    assert result["messages"][-1].content == "done"


@pytest.mark.parametrize("claimed", [True, False], ids=["fenced", "unfenced"])
async def test_the_resume_of_a_run_prepared_before_the_pin_keeps_the_flag_off_rule(
    monkeypatch: pytest.MonkeyPatch, claimed: bool
) -> None:
    conversation_id, agent_id, first = await _running_run()
    resumed = await _resume_run(first, claimed=claimed)  # the parent never stored a pin

    after = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), resumed, _model())

    assert _guards(after) == []
    assert (await _metadata(resumed))[GUARD_PIN_KEY] is False


async def test_an_unfenced_run_pins_its_first_answer_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run no worker claimed is pinned by its id, so its own resume can follow it."""
    conversation_id, agent_id, first = await _running_run()
    resumed = await _resume_run(first, claimed=False)
    assert isinstance(resumed, uuid.UUID)
    async with TestSession() as db:
        row = await db.get_one(ConversationRun, resumed)
        row.source = "chat"  # an unclaimed chat start, not a resume
        await db.commit()

    first_prepare = await _prepare(
        monkeypatch, _cfg(conversation_id, agent_id, []), resumed, _model()
    )
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    again = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), resumed, _model())

    assert len(_guards(first_prepare)) == 1 and len(_guards(again)) == 1
    assert (await _metadata(resumed))[GUARD_PIN_KEY] is True


@pytest.mark.parametrize("parent_pin", [False, None])
async def test_authz_enforcement_still_guards_a_resume_whose_parent_had_no_guard(
    monkeypatch: pytest.MonkeyPatch, parent_pin: bool | None
) -> None:
    """Inheriting covers only what the card flag added: when run types are enforced, a
    resume gets the guard (denied tools, per-call checks) as it did before the flag."""
    from app.agent_runtime.runtime import connection_guard

    conversation_id, agent_id, first = await _running_run()
    async with TestSession() as db:
        run = await lock_run_fence(db, first)
        metadata = dict(run.metadata_json or {})
        metadata.pop(GUARD_PIN_KEY, None)
        if parent_pin is not None:
            metadata[GUARD_PIN_KEY] = parent_pin
        run.metadata_json = metadata
        await db.commit()
    resumed = await _resume_run(first, claimed=False)
    asked: list[bool] = []

    def enforced(_cfg: Any, _tools: Any, *, mode: str, card: bool) -> bool:
        asked.append(card)
        return True  # what an enforced run type with an access plan answers

    monkeypatch.setattr(connection_guard, "guard_wanted", enforced)
    cfg = _cfg(conversation_id, agent_id, [])

    assert await connection_guard.pinned_guard(cfg, [], mode="interrupt", run_id=str(resumed))
    assert asked == [False]  # the flag is not what decided it
    assert (await _metadata(resumed))[GUARD_PIN_KEY] is True


async def test_a_failed_pin_lookup_keeps_the_flag_off_rule_for_the_run_and_its_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the flag on, a run whose pin could not be read or stored gets no guard, like a
    run from before the pin, so its resume (which then finds no pin) builds the same graph."""
    import app.database as database

    conversation_id, agent_id, first = await _running_run()
    parent_id = await _resume_run(first, claimed=False)
    assert isinstance(parent_id, uuid.UUID)
    real = database.tenant_session

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("pool timeout")

    monkeypatch.setattr(database, "tenant_session", broken)
    failed = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), parent_id, _model())
    monkeypatch.setattr(database, "tenant_session", real)
    resumed = await _prepare(monkeypatch, _cfg(conversation_id, agent_id, []), parent_id, _model())

    assert _guards(failed) == [] and _guards(resumed) == []
    assert _names(failed) == _names(resumed)
