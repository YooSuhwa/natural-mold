"""Retained room facts and private pending work have different recipients."""

import re
from dataclasses import fields, replace
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.fake import FakeAuthz
from app.authz.org_context import OrgContext
from app.authz.room_work_audience import (
    RoomAssignmentSummaryAudience,
    RoomPostAudience,
    RoomRunDetailAudience,
    RoomWaitAudience,
    require_room_work_audience,
)
from app.authz.service import AuthzService
from app.conversation_gate.policy import read_admission_policy
from app.conversation_gate.room_delivery import ROOM_ASSIGNMENT_FIXTURE_TEXT, room_message_digest
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.room_work import RoomMessage
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, Unavailable
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def admitted(db: AsyncSession, rows: ExecutionRows) -> None:
    message = await db.get_one(RoomMessage, rows.request.message_id)
    policy = await read_admission_policy(db, rows.actor.tenant_id)
    message.body = ROOM_ASSIGNMENT_FIXTURE_TEXT
    message.policy_version = policy.version
    message.detector_version = policy.detector_version
    message.body_digest = room_message_digest(message)
    await db.flush()


def rights(rows: ExecutionRows, *actors: OrgContext) -> AuthzService:
    grants = {
        (f"user:{actor.user_id}", verb, obj)
        for actor in actors
        for verb, obj in (
            ("can_view", f"room:{rows.room.id}"),
            ("can_request", f"room:{rows.room.id}"),
            ("can_run", f"agent:{rows.agent.id}"),
        )
    }
    return AuthzService(FakeAuthz(frozenset(grants)), mode="enforce")


async def add_reader(db: AsyncSession, rows: ExecutionRows, actor: OrgContext) -> UUID:
    db.add(
        ResourceGrant(
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            resource_type="room",
            resource_id=rows.room.id,
            relation="manager",
            principal_type="user",
            principal_id=actor.user_id,
        )
    )
    await db.flush()
    [period] = await seed_confirmed_membership(db, actor.user_id, rows.room)
    return period.id


def assert_no_payload_read(statements: list[str]) -> None:
    private_columns = re.compile(
        r"\b(?:room_messages\.body|conversation_run_inputs\.input_payload|"
        r"approval_requests\.actions|room_question_waits\.answer_encrypted)\b"
    )
    assert statements
    assert not any(private_columns.search(statement.lower()) for statement in statements)


async def test_later_manager_reads_public_facts_but_only_requester_reads_private_facts(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True, identity_mode="per_user")
    await admitted(db, rows)
    reader = unit_context(OTHER_USER_ID)
    reader_period = await add_reader(db, rows, reader)
    authz = rights(rows, rows.actor, reader)
    post = RoomPostAudience(rows.request.message_id)
    summary = RoomAssignmentSummaryAudience(rows.request.id, rows.assignment.id)
    assert rows.approval is not None
    wait = RoomWaitAudience(rows.request.id, rows.assignment.id, rows.approval.id, "approval")
    detail = RoomRunDetailAudience(rows.request.id, rows.assignment.id, rows.run.id)
    for actor, period_id in ((reader, reader_period), (rows.actor, rows.period.id)):
        for target, kind in ((post, "post"), (summary, "assignment_summary")):
            with queue_resource_sql(db) as sql:
                grant = await require_room_work_audience(
                    db, actor, rows.room.id, target, authz=authz
                )
            assert grant.kind == kind and grant.member_period_id == period_id
            assert {f.name for f in fields(grant)} == {"kind", "member_period_id"}
            assert_no_payload_read(sql)
    for target in (wait, detail):
        with queue_resource_sql(db) as sql:
            grant = await require_room_work_audience(
                db, rows.actor, rows.room.id, target, authz=authz
            )
        assert_no_payload_read(sql)
        assert grant.member_period_id == rows.period.id
        for actor in (reader, replace(rows.actor, org_id=OTHER_ORG_ID)):
            with pytest.raises(AppError) as denied:
                await require_room_work_audience(db, actor, rows.room.id, target, authz=authz)
            assert denied.value.status == 404


async def test_fresh_membership_period_reads_retained_public_facts_without_reviving_private_work(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    await admitted(db, rows)
    service = rights(rows, rows.actor)
    assert rows.approval is not None
    wait = RoomWaitAudience(rows.request.id, rows.assignment.id, rows.approval.id, "approval")
    detail = RoomRunDetailAudience(rows.request.id, rows.assignment.id, rows.run.id)
    for target in (wait, detail):
        assert (
            await require_room_work_audience(db, rows.actor, rows.room.id, target, authz=service)
        ).member_period_id == rows.period.id

    # The separate grant lifecycle suite covers the transitions that close and reopen this row.
    rows.period.ended_at = datetime.now(UTC)
    await db.flush()
    [new_period] = await seed_confirmed_membership(db, rows.actor.user_id, rows.room)
    for target in (
        RoomPostAudience(rows.request.message_id),
        RoomAssignmentSummaryAudience(rows.request.id, rows.assignment.id),
    ):
        assert (
            await require_room_work_audience(db, rows.actor, rows.room.id, target, authz=service)
        ).member_period_id == new_period.id
    for target in (wait, detail):
        with pytest.raises(AppError) as denied:
            await require_room_work_audience(db, rows.actor, rows.room.id, target, authz=service)
        assert denied.value.status == 404


async def test_mismatched_room_request_or_physical_run_has_no_visible_fact(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    other = await seed_unit_room_execution(db)
    await admitted(db, rows)
    await admitted(db, other)
    for target in (
        RoomPostAudience(other.request.message_id),
        RoomAssignmentSummaryAudience(other.request.id, rows.assignment.id),
        RoomRunDetailAudience(rows.request.id, rows.assignment.id, other.run.id),
        RoomRunDetailAudience(rows.request.id, rows.assignment.id, uuid4()),
    ):
        with pytest.raises(AppError) as denied:
            await require_room_work_audience(
                db, rows.actor, rows.room.id, target, authz=rights(rows, rows.actor)
            )
        assert denied.value.status == 404


async def test_public_post_requires_its_authors_historical_room_membership(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    other_room = await seed_unit_room_execution(db)
    await admitted(db, rows)
    service = rights(rows, rows.actor)
    message = await db.get_one(RoomMessage, rows.request.message_id)
    reader = unit_context(OTHER_USER_ID)
    other_reader_period = await add_reader(db, rows, reader)
    for wrong_period_id in (other_room.period.id, other_reader_period, uuid4()):
        message.member_period_id = wrong_period_id
        message.body_digest = room_message_digest(message)
        await db.flush()
        with queue_resource_sql(db) as sql, pytest.raises(AppError) as denied:
            await require_room_work_audience(
                db, rows.actor, rows.room.id, RoomPostAudience(message.id), authz=service
            )
        assert denied.value.status == 404
        assert_no_payload_read(sql)


@pytest.mark.parametrize("mode", ["legacy", "shadow"])
async def test_single_user_owner_reads_retained_facts_without_a_confirmed_fga_tuple(
    db: AsyncSession, mode: Literal["legacy", "shadow"]
) -> None:
    rows = await seed_unit_room_execution(db)
    await admitted(db, rows)
    rows.period.confirmed_sources = None
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, reader)
    service = AuthzService(Unavailable(), mode=mode)
    for target in (
        RoomPostAudience(rows.request.message_id),
        RoomAssignmentSummaryAudience(rows.request.id, rows.assignment.id),
        RoomRunDetailAudience(rows.request.id, rows.assignment.id, rows.run.id),
    ):
        assert (
            await require_room_work_audience(db, rows.actor, rows.room.id, target, authz=service)
        ).member_period_id == rows.period.id
        with pytest.raises(AppError) as denied:
            await require_room_work_audience(db, reader, rows.room.id, target, authz=service)
        assert denied.value.status == 404


async def test_multiplayer_missing_authz_response_cannot_release_retained_facts(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    await admitted(db, rows)
    with queue_resource_sql(db) as sql, pytest.raises(AppError) as unavailable:
        await require_room_work_audience(
            db,
            rows.actor,
            rows.room.id,
            RoomPostAudience(rows.request.message_id),
            authz=AuthzService(Unavailable(), mode="enforce"),
        )
    assert unavailable.value.status == 503
    assert_no_payload_read(sql)
