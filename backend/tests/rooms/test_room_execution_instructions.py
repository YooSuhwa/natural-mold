"""An assignment keeps its room instructions across edits and loses access on revocation."""

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.root_context import RoomInstructionMiddleware
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.room_execution_scope import room_context_for_input
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_instructions import read_run_instructions
from app.dependencies import CurrentUser
from app.exceptions import NotFoundError
from app.models.organization import Tenant
from app.models.room import Room, RoomAgent, RoomInstructionVersion, RoomMemberPeriod
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomDelivery
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.schemas.room_collaboration import RoomPlanStep
from app.schemas.room_metadata_commands import RoomInstructionsCommand
from app.services.conversation_agent_context import resolve_agent_context
from app.services.room_journal import claim_command, command_digests, finish_command
from app.services.room_metadata import apply_room_metadata, prepare_room_metadata
from app.services.room_work import admit_room_request
from tests.authz.d04_support import allow
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_message, make_direct_work


async def _save(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room: UUID,
    period: UUID,
    version: int,
    text: str,
) -> UUID:
    command = RoomInstructionsCommand.model_validate(
        {
            "operation": "room_instructions",
            "clientRequestId": str(uuid4()),
            "text": text,
            "expectedVersion": version - 1,
        }
    )
    fields = command.model_dump(mode="json", by_alias=True)
    key = command.client_request_id
    digests = command_digests(
        actor,
        room_id=room,
        command_id=key,
        operation=command.operation,
        payload=fields,
        member_period_id=period,
    )
    proof = await prepare_room_metadata(
        db, actor, authz, room, command, command_digest=digests.select(None)[1]
    )
    receipt, replayed = await claim_command(
        db,
        actor,
        room_id=room,
        command_id=key,
        operation=command.operation,
        payload=fields,
        member_period_id=period,
    )
    assert not replayed
    result = await apply_room_metadata(db, actor, authz, room, command, proof, receipt)
    await finish_command(db, receipt, dict(result))
    await db.commit()
    return proof.scope.target_id


async def test_existing_attempt_reads_its_original_pin_only_under_current_authority(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db)
    actor = work.actor
    room_id, period_id = work.room.id, work.period.id
    message_id, agent_id = work.message.id, work.agents[0].id
    authz = direct_work_authz(
        work.room,
        work.agents,
        extra=allow(
            ("can_edit_room", f"room:{room_id}"),
            ("can_use", f"llm_model:{work.agents[0].model_id}"),
        ),
    )
    await bind_request_authz(authz)
    first_id = await _save(db, actor, authz, room_id, period_id, 1, "Cite the collection period.")
    request = await admit_room_request(
        db, actor, message_id=message_id, agent_ids=[agent_id], authz=authz
    )
    attempt = await db.scalar(select(RoomAssignment).where(RoomAssignment.request_id == request.id))
    assert attempt is not None and attempt.instruction_version_id == first_id
    input_id = await db.scalar(
        select(RoomDelivery.input_id).where(RoomDelivery.assignment_id == attempt.id)
    )
    assert input_id is not None
    await db.commit()

    second_id = await _save(db, actor, authz, room_id, period_id, 2, "Count validated sources.")
    assert second_id != first_id
    ctx = await room_context_for_input(db, input_id, actor=actor, authz=authz)
    assert await read_run_instructions(db, ctx) == "Cite the collection period."
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="test-only-key"),
    )
    cfg = await resolve_agent_context(
        db,
        ctx.conversation_id,
        CurrentUser(actor.user_id, "tester@example.test", "Tester"),
        context=ctx,
        include_subagents=False,
    )
    assert cfg.room_instructions == "Cite the collection period."
    assert cfg.room_instructions not in cfg.system_prompt
    with pytest.raises(GateRejected) as unprotected:
        RoomInstructionMiddleware.for_config(cfg)
    assert unprotected.value.reason == GateReason.INVALID_ADMISSION
    cfg.conversation_gate = await read_room_publication_policy(db, actor.tenant_id)
    assert [note.block for note in RoomInstructionMiddleware.for_config(cfg)] == [
        cfg.room_instructions
    ]
    await db.commit()

    new_message = await make_direct_message(
        db,
        await db.get_one(Room, room_id),
        await db.get_one(RoomMemberPeriod, period_id),
        [agent_id],
    )
    new_request = await admit_room_request(
        db, actor, message_id=new_message.id, agent_ids=[agent_id], authz=authz
    )
    assert (
        await db.scalar(
            select(RoomAssignment.instruction_version_id).where(
                RoomAssignment.request_id == new_request.id
            )
        )
        == second_id
    )
    await db.commit()

    tenant = await db.get_one(Tenant, actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    await db.flush()
    with pytest.raises(GateRejected) as policy_changed:
        await read_run_instructions(db, ctx)
    assert policy_changed.value.reason == GateReason.STALE_POLICY
    await db.rollback()

    original = await db.get_one(RoomInstructionVersion, first_id)
    original.body = "Unsigned text"
    await db.flush()
    with pytest.raises(GateRejected) as denied:
        await read_run_instructions(db, ctx)
    assert denied.value.reason == GateReason.INVALID_ADMISSION
    await db.rollback()

    period = await db.get_one(RoomMemberPeriod, period_id)
    period.ended_at = period.joined_at
    await db.flush()
    with pytest.raises(NotFoundError):
        await read_run_instructions(db, ctx)


async def test_instruction_reaches_the_protected_root_model_but_not_its_checkpoint() -> None:
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime.lease_middleware_policy import unsupported_middleware
    from app.conversation_gate.policy import GatePolicy
    from tests.test_conversation_gate_model import _build_agent, _RecordingModel

    note = "Cite the reporting period from the approved room brief."
    model = _RecordingModel(responses=[AIMessage(id="result", content="Ready")])
    middleware = RoomInstructionMiddleware(note)
    assert unsupported_middleware([middleware]) is None
    store = InMemorySaver()
    graph = _build_agent(
        model,
        [],
        "Org policy applies.",
        middleware=[middleware],
        checkpointer=store,
        conversation_gate=GatePolicy(uuid4(), "enforce", surface="room_text"),
    )
    config = {"configurable": {"thread_id": str(uuid4())}}
    await graph.ainvoke(
        {"messages": [HumanMessage(id="initial", content="Draft a report.")]}, config
    )
    sent = model.seen[0]
    named = [(msg.name, msg.content) for msg in sent if isinstance(msg, HumanMessage)]
    assert named == [("moldy_room_instructions", note), (None, "Draft a report.")]
    state = await graph.aget_state(config)
    assert [msg.content for msg in state.values["messages"]] == ["Draft a report.", "Ready"]


async def test_team_step_is_delivered_even_without_room_wide_instructions(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db)
    actor, agent = work.actor, work.agents[0]
    authz = direct_work_authz(
        work.room,
        work.agents,
        extra=allow(("can_use", f"llm_model:{agent.model_id}")),
    )
    await bind_request_authz(authz)
    request = await admit_room_request(
        db, actor, message_id=work.message.id, agent_ids=[agent.id], authz=authz
    )
    attempt = await db.scalar(select(RoomAssignment).where(RoomAssignment.request_id == request.id))
    assert attempt and attempt.instruction_version_id is None
    input_id = await db.scalar(
        select(RoomDelivery.input_id).where(RoomDelivery.assignment_id == attempt.id)
    )
    assert input_id
    await db.commit()
    ctx = await room_context_for_input(db, input_id, actor=actor, authz=authz)
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="test-only-key"),
    )
    cfg = await resolve_agent_context(
        db,
        ctx.conversation_id,
        CurrentUser(actor.user_id, "tester@example.test", "Tester"),
        context=ctx,
        include_subagents=False,
    )
    cfg.conversation_gate = await read_room_publication_policy(db, actor.tenant_id)
    assert not RoomInstructionMiddleware.for_config(cfg)
    cfg.room_instructions = "Unversioned free text must never become a room instruction."
    with pytest.raises(GateRejected):
        RoomInstructionMiddleware.for_config(cfg)
    from app.conversation_gate.room_instructions import STEP_INSTRUCTIONS

    cfg.room_instructions = STEP_INSTRUCTIONS["draft"]
    assert [note.block for note in RoomInstructionMiddleware.for_config(cfg)] == [
        cfg.room_instructions
    ]


@pytest.mark.parametrize("role", ["researcher", "reviewer", "writer", "member"])
async def test_individual_opinion_identifies_the_assigned_room_role(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    from app.conversation_gate.room_instructions import BUILTIN_DIRECTIONS

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db)
    actor, agent = work.actor, work.agents[0]
    authz = direct_work_authz(
        work.room,
        work.agents,
        extra=allow(("can_use", f"llm_model:{agent.model_id}")),
    )
    await bind_request_authz(authz)
    seat = await db.scalar(
        select(RoomAgent).where(RoomAgent.room_id == work.room.id, RoomAgent.agent_id == agent.id)
    )
    assert seat
    seat.role = role
    await db.flush()
    request = await admit_room_request(
        db, actor, message_id=work.message.id, agent_ids=[agent.id], authz=authz
    )
    attempt = await db.scalar(select(RoomAssignment).where(RoomAssignment.request_id == request.id))
    assert attempt
    input_id = await db.scalar(
        select(RoomDelivery.input_id).where(RoomDelivery.assignment_id == attempt.id)
    )
    assert input_id
    await db.commit()
    ctx = await room_context_for_input(db, input_id, actor=actor, authz=authz)
    step = RoomPlanStep(agent_id=agent.id, purpose="opinion")
    monkeypatch.setattr(
        "app.services.room_collaboration.planned_steps",
        AsyncMock(return_value={attempt.id: (step, None)}),
    )
    note = await read_run_instructions(db, ctx)
    assert note and note in BUILTIN_DIRECTIONS
    assert f"Room role is {role}." in note
    assert "individual opinion" in note
    assert "exactly one sentence" in note
    assert "without inventing statistics" in note
    assert agent.name not in note


@pytest.mark.parametrize(
    ("role", "purpose"),
    [
        ("writer", "draft"),
        ("reviewer", "review"),
        ("researcher", "investigate"),
        ("member", "investigate"),
    ],
)
def test_mentioned_contributor_uses_current_room_role(role: str, purpose: str) -> None:
    from app.schemas.room_authors import RoomRosterEntry
    from app.services.room_collaboration import _direct_contribution

    agent = RoomRosterEntry(
        kind="agent",
        id=uuid4(),
        display_name="Member",
        role_label=role,
        can_request=True,
        can_mention=True,
    )
    step = _direct_contribution(agent)
    assert (step.agent_id, step.purpose) == (agent.id, purpose)
    for excluded in (
        None,
        agent.model_copy(update={"can_request": False}),
        agent.model_copy(update={"kind": "user"}),
    ):
        with pytest.raises(NotFoundError):
            _direct_contribution(excluded)
