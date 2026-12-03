"""Compile a business agent through the Room worker and resume its original typed question."""

from pathlib import Path
from uuid import UUID

import pytest
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, StateSnapshot
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import runtime_agent_preparation, runtime_component_builder
from app.agent_runtime.e2e_scripted_model import ASK_USER_VARIANTS, E2EScriptedChatModel
from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.model_provider_registry import PROVIDER_MAP
from app.agent_runtime.room_text_surface import configure_room_text
from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, ROOM_CONTROL_VERSION
from app.dependencies import CurrentUser
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_run_interrupts import interrupt_id_from_events
from app.tenancy.attribution import attribute_run
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_run_jobs import _pin_room_text


async def test_business_room_worker_emits_and_resumes_native_requester_question(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = await seed_unit_room_execution(db)
    db.add(
        ConversationRunAgent(
            run_id=rows.run.id,
            agent_id=rows.agent.id,
            agent_id_snapshot=rows.agent.id,
            role="root",
            path=[],
            identity_mode_at_accept=rows.agent.identity_mode,
            **attribute_run("chat", rows.actor, rows.agent).participant_columns(),
        )
    )
    model = await db.get_one(Model, rows.agent.model_id)
    model.provider = "e2e_scripted"
    await _pin_room_text(db, rows, "off")
    rows.run.status = "running"
    rows.run.metadata_json = {
        **(rows.run.metadata_json or {}),
        ROOM_CONTROL_METADATA_KEY: ROOM_CONTROL_VERSION,
    }
    await db.commit()
    room = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    assert isinstance(room.run_id, UUID)
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    monkeypatch.setitem(PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)
    for module in (
        "app.agent_runtime.room_call_guard",
        "app.conversation_gate.model_middleware",
        "app.conversation_gate.room_model_materials",
        "app.conversation_gate.room_model_supplements",
    ):
        monkeypatch.setattr(f"{module}.tenant_session", lambda actor: TestSession())
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr(
        "app.agent_runtime.langgraph_streaming.protected_stream_error", lambda exc: exc
    )
    store = InMemorySaver()
    monkeypatch.setattr(runtime_agent_preparation, "_fenced_saver", lambda: store)
    monkeypatch.setattr(runtime_component_builder, "_DATA_DIR", tmp_path)
    cfg = await resolve_agent_context(
        db,
        room.conversation_id,
        CurrentUser(room.user_id, "requester@example.test", "Requester"),
        context=room,
        room_text_policy=GatePolicy.from_snapshot(
            room.tenant_id, rows.input.admission_policy_snapshot
        ),
    )
    configure_room_text(cfg)
    assert (
        cfg.room_controls_enabled and cfg.provider == "e2e_scripted" and not cfg.middleware_configs
    )
    run_row = await db.get_one(ConversationRun, room.run_id)
    owner = claim_run_owner(run_row, "native-preparation")
    await db.commit()
    marker = "E2E_ASK_USER_TEXT"
    variant = ASK_USER_VARIANTS[marker]
    answer = "The requested tone"
    run_id = str(room.run_id)

    async def turn(value: Command | None = None) -> tuple[list[dict], str, StateSnapshot]:
        graph, messages, config = await runtime_component_builder._prepare_agent(
            cfg,
            run_id=run_id,
            messages_history=[{"role": "user", "content": marker}],
        )
        trace = []
        errors = []
        persisted = []

        async def persist(events: list[dict]) -> None:
            persisted.extend(events)

        wire = "".join(
            [
                frame
                async for frame in stream_agent_response_langgraph(
                    graph,
                    value if value is not None else {"messages": messages},
                    config,
                    run_id=run_id,
                    room_controls_enabled=cfg.room_controls_enabled,
                    output_policy=cfg.conversation_gate,
                    trace_sink=trace,
                    error_sink=errors,
                    persist_callback=persist,
                )
            ]
        )
        if errors:
            raise errors[0].error
        for public in (wire, repr(trace), repr(persisted)):
            assert variant["args"]["question"] not in public and answer not in public
        return trace, wire, await graph.aget_state(config)

    with run_fence_scope(owner):
        events, _, pending = await turn()
        [slot] = pending.interrupts
        assert slot.value == {"type": "ask_user", **variant["args"]}
        assert interrupt_id_from_events(events) == slot.id
        assert events[-1]["data"] == {"event": "interrupted"}
        final, wire, state = await turn(
            Command(resume={slot.id: {"decisions": [{"type": "respond", "message": answer}]}})
        )
    assert final[-1]["data"] == {"event": "completed"} and variant["final"] in wire
    [answered] = [msg for msg in state.values["messages"] if isinstance(msg, ToolMessage)]
    assert answered.name == "ask_user" and answered.content == answer
