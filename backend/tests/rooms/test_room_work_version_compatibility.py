"""Deferred commands accepted before i73 use the backfilled, immutable input revision."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room_journal import RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from tests.rooms.room_work_command_fixture import make_command_work


async def test_pending_reassignment_survives_input_version_backfill(db: AsyncSession) -> None:
    work = await make_command_work(db)
    accepted = await work.send(
        work.scene.actor, "reassign", expected=work.original, target=work.new_agent_id
    )
    assert accepted.status == "stopping"

    previous = await db.get_one(RoomAssignment, work.original, populate_existing=True)
    request = await db.get_one(RoomRequest, previous.request_id)
    message = await db.get_one(RoomMessage, request.message_id)
    pending = await db.get_one(RoomWorkCommand, accepted.id)
    # i72 contained the consent terms but no revision fields. i73 supplies v1
    # for its existing messages, requests and attempts in the same migration.
    pending.snapshot = {
        key: value
        for key, value in pending.snapshot.items()
        if key
        not in {
            "input_version",
            "input_message_id",
            "effective_input_version",
            "effective_input_message_id",
        }
    }
    db.add(
        RoomMessageVersion(
            tenant_id=message.tenant_id,
            org_id=message.org_id,
            room_id=message.room_id,
            message_id=message.id,
            version=1,
            state="posted",
            body=message.body,
            body_digest=message.body_digest,
            policy_version=message.policy_version,
            policy_semantic_digest=message.policy_semantic_digest,
            detector_version=message.detector_version,
            target_agent_ids=message.target_agent_ids,
        )
    )
    await db.flush()
    message.current_version = request.input_version = previous.input_version = 1
    previous.input_message_id = message.id
    await db.commit()

    await work.advance(accepted)
    rows = (
        await db.execute(
            select(
                RoomAssignment.agent_id,
                RoomAssignment.input_message_id,
                RoomAssignment.input_version,
            )
            .where(RoomAssignment.task_id == work.task_id)
            .order_by(RoomAssignment.attempt_no)
        )
    ).all()
    assert rows == [
        (previous.agent_id, message.id, 1),
        (work.new_agent_id, message.id, 1),
    ]
