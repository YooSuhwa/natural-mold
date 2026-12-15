"""The protected graph can offer only the specifically configured, authorized clock."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
from app.agent_runtime.recovery_read_tool import before_read_return
from app.agent_runtime.room_clock_approval import (
    RoomClockTool,
    bind_run_clock,
    clock_approval_configured,
    is_clock_resource,
    is_room_clock_tool,
    recheck_locked_clock,
    require_enabled_clock,
    selected_clock_id,
    settle_room_clock,
)
from app.agent_runtime.room_resource_connections import (
    capture_room_tool_connection,
)
from app.agent_runtime.room_text_surface import configure_room_text
from app.agent_runtime.runtime.interrupts import _build_interrupt_on_policy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tool_factory import (
    _build_current_datetime_tool,
    create_builtin_tool,
    create_tool_for_runtime,
)
from app.authz.room_execution_scope import room_context_for_run
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_approval_checkpoint import clock_checkpoint_enabled
from app.conversation_gate.room_model_tools import allowed_room_tools
from app.dependencies import CurrentUser
from app.models.resource_policy import ResourcePolicy
from app.models.tool import AgentToolLink, Tool
from app.services.conversation_agent_context import resolve_agent_context
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.test_room_run_jobs import _pin_room_text
from tests.test_conversation_gate_model import _RecordingModel

_ASK = {"allowed_decisions": ["approve", "reject"]}


def _middleware(setting: object) -> list[dict]:
    return [
        {"type": "human_in_the_loop", "params": {"interrupt_on": {"current_datetime": setting}}}
    ]


@pytest.mark.parametrize("setting", [False, {}, {"when": "never"}, {"allowed_decisions": ["edit"]}])
def test_ambiguous_or_conditional_authority_cannot_open_clock(setting: object) -> None:
    assert not clock_approval_configured(_middleware(setting))


def test_approval_guidance_only_applies_to_the_room_clock() -> None:
    assert "같은 승인을 다시 묻지" in _build_current_datetime_tool(RoomClockTool).description
    assert "승인" not in _build_current_datetime_tool().description


async def test_invalid_clock_output_is_refused_before_the_native_read_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.agent_runtime.tool_factory.build_temporal_context",
        lambda: {"unexpected": "unapproved text"},
    )
    receipt = AsyncMock()
    with before_read_return(receipt), pytest.raises(GateRejected):
        await _build_current_datetime_tool(RoomClockTool).ainvoke({})
    receipt.assert_not_awaited()


async def test_company_disabling_the_clock_applies_to_existing_runs(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    await require_enabled_clock(db, rows.actor.tenant_id)
    db.add(
        ResourcePolicy(
            tenant_id=rows.actor.tenant_id, resource_key="builtin:current_datetime", enabled=False
        )
    )
    await db.flush()
    with pytest.raises(GateRejected):
        await require_enabled_clock(db, rows.actor.tenant_id)


@pytest.mark.parametrize("platform", [True, False])
async def test_current_grant_and_review_setting_select_a_single_native_clock(
    db: AsyncSession, platform: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.agent.middleware_configs = _middleware(_ASK)
    resource = Tool(
        name="Registered clock",
        definition_key="builtin:current_datetime",
        is_system=platform,
        tenant_id=None if platform else rows.actor.tenant_id,
        org_id=None if platform else rows.actor.org_id,
        user_id=None if platform else rows.actor.user_id,
    )
    db.add(resource)
    await db.flush()
    db.add(
        AgentToolLink(agent_id=rows.agent.id, tool_id=resource.id, delegated_by=rows.actor.user_id)
    )
    await _pin_room_text(db, rows, "off")
    rows.run.metadata_json = {**(rows.run.metadata_json or {}), "room_control_version": 5}
    await db.flush()
    room = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, actor=rows.actor)
    monkeypatch.setattr(
        "app.conversation_gate.room_text.room_text_commands_available", lambda: True
    )
    policy = await read_room_publication_policy(db, room.tenant_id)
    user = CurrentUser(room.user_id, "requester@example.test", "Requester")
    cfg = await resolve_agent_context(
        db, room.conversation_id, user, context=room, room_text_policy=policy
    )
    configure_room_text(cfg)
    assert room.control_version == 5 and selected_clock_id(cfg.tools_config) == resource.id
    pin = capture_room_tool_connection(cfg.tools_config[0])
    assert pin.resource_id == resource.id and pin.clock_policy_digest
    await recheck_locked_clock(db, room, (pin,))
    await db.execute(
        update(Tool)
        .where(Tool.id == resource.id)
        .values(enabled=False)
        .execution_options(synchronize_session=False)
    )
    assert resource.enabled
    with pytest.raises(GateRejected):
        await recheck_locked_clock(db, room, (pin,))
    resource.enabled = True
    await db.flush()
    generic = create_builtin_tool("builtin:current_datetime")
    assert generic is not None and not is_room_clock_tool(generic)
    set_ = prepared_tool_set(
        cfg.tools_config, create_tool=create_tool_for_runtime, allow_mcp=True, stored_policy=False
    )
    [clock] = allowed_room_tools(policy, room, set_.tools)
    assert is_room_clock_tool(clock)
    assert not allowed_room_tools(policy, room, [generic])
    interrupts = _build_interrupt_on_policy(
        cfg.middleware_configs, [clock], include_ask_user=False, is_trigger_mode=False
    )
    with chat_model_build(policy, room=room):
        graph = build_agent(
            _RecordingModel(responses=[]),
            [clock],
            "Time",
            interrupt_on=interrupts,
            checkpointer=InMemorySaver(),
        )
    assert clock_checkpoint_enabled(graph, policy)
    assert settle_room_clock(policy, [clock], {"current_datetime": False}) == (
        [],
        {"current_datetime": False},
        False,
    )
    bind_run_clock(rows.run, resource.id)
    bind_run_clock(rows.run, resource.id, recovering=True)
    with pytest.raises(GateRejected):
        bind_run_clock(rows.run, uuid4(), recovering=True)
    assert is_clock_resource(resource, rows.actor)
    resource.parameters = {"timezone": "UTC"}
    assert not is_clock_resource(resource, rows.actor)
    resource.parameters = {}
    for strict in [
        replace(policy, mode="enforce"),
        replace(policy, mode="observe", prohibit_original=True),
    ]:
        cfg.conversation_gate = strict
        configure_room_text(cfg)
        assert not cfg.tools_config and not allowed_room_tools(strict, room, [clock])
