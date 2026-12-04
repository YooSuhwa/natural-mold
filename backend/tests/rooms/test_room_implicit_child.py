"""A protected room's provider cannot dispatch even the SDK's implicit child."""

from collections.abc import Sequence
from typing import Any
from uuid import uuid4

import pytest
from deepagents.backends import StateBackend
from deepagents.middleware.subagents import create_sub_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_compile import compile_children, compile_root
from app.agent_runtime.prepared_subagent_catalog import build_prepared_child_catalog
from app.agent_runtime.prepared_task_tool_handler import PreparedStateProjector
from app.agent_runtime.runtime_agent_builder import build_agent
from app.authz.room_execution_scope import room_context_for_run
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy, read_admission_policy
from app.conversation_gate.room_delivery import ROOM_ASSIGNMENT_FIXTURE_TEXT
from app.models.organization import Tenant
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    GateMode,
)
from tests.authz.runtime_prototype import ScriptedModel
from tests.authz.test_prepared_runtime_installed_compiler import RecordingAdmission, task_call
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution


class Provider(ScriptedModel):
    """Record the tools LangChain actually transmits on each synthetic model call."""

    sent_tools: list[tuple[str, ...]] = []

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        return self.bind(tools=tuple(tool.name for tool in tools), **kwargs)

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.sent_tools.append(tuple(kwargs.pop("tools", ())))
        return super()._generate(messages, *args, **kwargs)


def graph_for(
    model: Provider, gate: GatePolicy | None, admission: RecordingAdmission, *, prepared: bool
) -> Any:
    if not prepared:
        with chat_model_build(gate):
            return build_agent(model, [], "Answer the request.", checkpointer=InMemorySaver())

    backend = StateBackend()
    catalog = build_prepared_child_catalog(
        [], model=model, tools=[], permissions=None, stored_policy={}
    )
    assert set(catalog.children) == {"root/general-purpose"}
    common: dict[str, Any] = {
        "backend": backend,
        "projector": PreparedStateProjector(),
        "admission_factory": lambda: admission,
        "skills": None,
        "interrupt_on": None,
    }
    runnables, _ = compile_children(
        catalog, guards=None, compile_child=create_sub_agent, parent_middleware=[], **common
    )
    return compile_root(
        model=model,
        tools=[],
        system_prompt="Answer the request.",
        catalog=catalog,
        runnables=runnables,
        app_middleware=[],
        checkpointer=InMemorySaver(),
        memory=None,
        conversation_gate=gate,
        **common,
    )


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
async def test_prepared_room_product_model_refuses_implicit_dispatch_in_every_mode(
    mode: GateMode,
) -> None:
    gate = GatePolicy(uuid4(), mode, surface="room_text")
    model = Provider(responses=[task_call("general-purpose", "implicit-child")])
    admission = RecordingAdmission()
    graph = graph_for(model, gate, admission, prepared=True)
    config: RunnableConfig = {"configurable": {"thread_id": str(uuid4())}}
    with pytest.raises(GateRejected) as denied:
        await graph.ainvoke({"messages": [HumanMessage(id="question", content="Help")]}, config)
    assert denied.value.reason == GateReason.UNSUPPORTED_FIELD
    assert model.sent_tools == [()]
    assert admission.calls == []


@pytest.mark.parametrize("prepared", [False, True], ids=["direct", "prepared"])
@pytest.mark.parametrize(
    "protected_room", [False, True], ids=["ordinary-control", "protected-room"]
)
async def test_unoffered_task_cannot_reach_implicit_child(
    db: AsyncSession, prepared: bool, protected_room: bool
) -> None:
    gate = None
    thread = uuid4()
    if protected_room:
        rows = await seed_unit_room_execution(db)
        scope = await room_context_for_run(
            db, rows.run.id, actor=rows.actor, authz=direct_work_authz(rows.room, [rows.agent])
        )
        tenant = await db.get_one(Tenant, scope.tenant_id)
        tenant.settings = {
            **tenant.settings,
            SETTINGS_KEY: ConversationGateConfig(
                web_mode="enforce", prohibit_original=True
            ).model_dump(),
            WEB_PUBLISHED_KEY: True,
        }
        await db.flush()
        gate = await read_admission_policy(db, scope.tenant_id)
        thread = scope.conversation_id

    # Both compiler paths can install general-purpose without any declared agent links.
    model = Provider(
        responses=[
            task_call("general-purpose", "implicit-child"),
            AIMessage(content="Child answer"),
            AIMessage(content="Root answer"),
        ]
    )
    admission = RecordingAdmission()
    graph = graph_for(model, gate, admission, prepared=prepared)
    config: RunnableConfig = {"configurable": {"thread_id": str(thread)}}
    input_state = {"messages": [HumanMessage(id="question", content=ROOM_ASSIGNMENT_FIXTURE_TEXT)]}
    if protected_room:
        with pytest.raises(GateRejected) as rejected:
            await graph.ainvoke(input_state, config)
        assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD
        assert model.sent_tools == [()]
        assert admission.calls == []
    else:
        result = await graph.ainvoke(input_state, config)
        assert result["messages"][-1].content == "Root answer"
        assert len(model.sent_tools) == 3
        assert "task" in model.sent_tools[0]
        if prepared:
            assert [child for _, child, _ in admission.calls] == ["root/general-purpose"]
