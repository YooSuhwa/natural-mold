"""Exposure may narrow at each boundary but cannot exceed either frozen admission."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.policy import read_room_publication_policy
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.agent_subagent import AgentSubAgentLink
from app.models.room_file import RoomMessageFileOutput
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_result_grade import (
    assignment_output_eligible,
    current_room_result_is_public,
    physical_output_eligible,
)
from tests.conftest import make_agent
from tests.rooms.room_execution_fixture import next_room_attempt, seed_unit_room_execution
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_fixed_root_freezes_recursive_per_user_source_before_config_changes(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db)
    assignment, request, run = rows.assignment, rows.request, rows.run
    link = (
        await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == run.id))
    ).one()

    # Legacy/synthetic native rows must not be retroactively opened by enabling Rooms text.
    assert not await assignment_output_eligible(db, assignment, request)
    revision = await admit_room_execution_text(db, rows)
    policy = await read_room_publication_policy(db, rows.room.tenant_id)
    assert revision.policy_version == policy.version

    fixed_child = await make_agent(db, model_id=rows.agent.model_id)
    private_child = await make_agent(db, model_id=rows.agent.model_id, identity_mode="per_user")
    nested_edge = AgentSubAgentLink(parent_agent_id=fixed_child.id, sub_agent_id=private_child.id)
    db.add_all(
        [AgentSubAgentLink(parent_agent_id=rows.agent.id, sub_agent_id=fixed_child.id), nested_edge]
    )
    await db.flush()
    assignment.room_output_public_eligible = await assignment_output_eligible(
        db, assignment, request
    )
    assert not assignment.room_output_public_eligible
    nested_edge.link_status = "broken"
    await db.flush()
    assert await assignment_output_eligible(db, assignment, request)
    run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    assert not await physical_output_eligible(db, assignment, request, run)

    # New, all-fixed admission, then a config change before the actual physical claim.
    assignment.room_output_public_eligible = True
    nested_edge.link_status = "active"
    await db.flush()
    link.room_output_public_eligible = await physical_output_eligible(db, assignment, request, run)
    assert not link.room_output_public_eligible
    nested_edge.link_status = "broken"
    await db.flush()
    assert not await current_room_result_is_public(db, assignment=assignment, physical=link)

    link.room_output_public_eligible = await physical_output_eligible(db, assignment, request, run)
    assert link.room_output_public_eligible
    assert await current_room_result_is_public(db, assignment=assignment, physical=link)
    nested_edge.link_status = "active"
    await db.flush()
    assert not await current_room_result_is_public(db, assignment=assignment, physical=link)


async def test_generated_file_and_private_checkpoint_keep_their_requester_audience(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    first = await seed_unit_room_execution(db)
    revision = await admit_room_execution_text(db, first)
    first_pin = await read_room_publication_policy(db, first.room.tenant_id)
    first.run.metadata_json = {ADMISSION_METADATA_KEY: first_pin.to_snapshot()}
    first_link = (
        await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == first.run.id))
    ).one()
    first.assignment.room_output_public_eligible = True
    first_link.room_output_public_eligible = True
    assert await current_room_result_is_public(db, assignment=first.assignment, physical=first_link)

    second = await next_room_attempt(db, first)
    second.assignment.input_message_id = revision.message_id
    second.assignment.input_version = 1
    second.assignment.room_output_public_eligible = True
    second.run.metadata_json = {ADMISSION_METADATA_KEY: first_pin.to_snapshot()}
    first_link.room_output_public_eligible = False
    assert not await physical_output_eligible(db, second.assignment, second.request, second.run)

    first_link.room_output_public_eligible = True
    # A later requester's private run sharing this conversation cannot rewrite the first grade.
    assert await current_room_result_is_public(db, assignment=first.assignment, physical=first_link)
    db.add(
        RoomMessageFileOutput(
            tenant_id=first.room.tenant_id,
            org_id=first.room.org_id,
            room_id=first.room.id,
            message_id=revision.message_id,
            message_version=1,
            result_file_format="markdown",
        )
    )
    await db.flush()
    assert not await assignment_output_eligible(db, second.assignment, second.request)
    assert not await current_room_result_is_public(
        db, assignment=first.assignment, physical=first_link
    )
