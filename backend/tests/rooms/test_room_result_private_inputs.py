"""Check private follow-up influence at the worker, journal and recipient snapshot boundaries."""

from uuid import UUID, uuid4

from sqlalchemy import select

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.database import tenant_session
from app.models.authz import ResourceGrant
from app.models.room_result import RoomAssignmentResult
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment
from app.schemas.room_timeline import RoomTimelineSnapshot
from app.services.room_journal import snapshot_journal
from app.services.room_result_recovery import recover_room_result
from app.services.room_timeline_scope import timeline_scope
from app.services.room_timeline_snapshot import snapshot_page, snapshot_response
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_result_publication import _events, _publish, _wire  # noqa: PLC2701
from tests.rooms.test_room_retry_versions import _send, scene  # noqa: PLC2701
from tests.rooms.test_room_supplement_result_source import (  # noqa: PLC2701
    _dispatch,
    _finish,
    _Physical,
    physical,
)

__all__ = ["physical", "scene"]


async def _bystander(work: DirectWork) -> tuple[OrgContext, AuthzService]:
    reader = unit_context(OTHER_USER_ID)
    async with TestSession() as db:
        db.add(
            ResourceGrant(
                tenant_id=reader.tenant_id,
                org_id=reader.org_id,
                resource_type="room",
                resource_id=work.room.id,
                relation="member",
                principal_type="user",
                principal_id=reader.user_id,
            )
        )
        await db.flush()
        await seed_confirmed_membership(db, reader.user_id, work.room)
        await db.commit()
    return reader, direct_work_authz(
        work.room,
        work.agents,
        extra=[(f"user:{reader.user_id}", "can_view", f"room:{work.room.id}")],
    )


async def _snapshot(actor: OrgContext, authz: AuthzService, room_id: UUID) -> RoomTimelineSnapshot:
    async with tenant_session(actor, maker=TestSession) as db:
        scope = await timeline_scope(db, actor, room_id=room_id, authz=authz)
        async with snapshot_journal(db, actor, room_id=room_id) as horizon:
            page, through = await snapshot_page(
                db, actor, scope, horizon, limit=100, before=None, around=None
            )
            return snapshot_response(actor, scope, page, through)


async def test_private_next_attempt_keeps_the_published_fixed_predecessor(
    physical: _Physical,
    room_share_sessions: None,
) -> None:
    scene, attempt = physical.scene, physical.room.assignment_id
    source, _ = await _finish(physical, ["original-final"])
    assert source and source.body == "Checked answer 1."
    original = await recover_room_result(scene.actor, physical.run)
    assert original is not None
    reader, authz = await _bystander(scene)
    before = await _snapshot(reader, authz, scene.room.id)
    public = {item.id: item for item in before.messages}
    assert (public[original].assignment_id, public[original].body) == (attempt, source.body)

    instruction = "Use the requester's confidential comparison for the next version."
    accepted = await _send(
        physical.client,
        scene,
        "room_followup",
        uuid4(),
        assignmentId=str(attempt),
        text=instruction,
    )
    successor_id = UUID(str(accepted["assignmentId"]))
    assert successor_id != attempt
    async with TestSession() as db:
        previous = await db.get_one(RoomAssignment, attempt)
        successor = await db.get_one(RoomAssignment, successor_id)
        supplement = (await db.scalars(select(RoomSupplement))).one()
        assert (previous.status, previous.is_current, previous.supplement_id) == (
            "completed",
            False,
            None,
        )
        assert (successor.supplement_id, supplement.placement, supplement.assignment_id) == (
            supplement.id,
            "next_attempt",
            attempt,
        )
        [event] = await _events(db, scene.room.id)
        assert (event.origin_id, event.assignment_id, event.audience) == (
            physical.run,
            attempt,
            "room",
        )
    assert await recover_room_result(scene.actor, physical.run) == original
    after = await _snapshot(reader, authz, scene.room.id)
    assert [row for row in after.messages if row.id == original] == [public[original]]
    assert instruction not in after.model_dump_json()


async def test_fixed_confirmed_private_followup_is_preview_until_requester_approves(
    physical: _Physical, room_share_sessions: None
) -> None:
    actor, run_id, room = physical.scene.actor, physical.run, physical.room
    assert room.identity_mode == "fixed"
    await _dispatch(physical, previously_answered={"first-answer"}, reply_id="revised-answer")
    source, _ = await _finish(physical, ["first-answer", "revised-answer"])
    assert source is not None and source.body == "Checked answer 2."

    bystander, authz = await _bystander(physical.scene)
    await bind_request_authz(authz)
    result_id = await recover_room_result(actor, run_id)
    assert result_id is not None
    async with TestSession() as db:
        row = await db.get_one(RoomAssignmentResult, result_id)
        assert not row.was_room_safe and row.approved_receipt_id is None
        [preview] = await _events(db, room.room_id)
        assert (
            preview.origin_kind,
            preview.origin_id,
            preview.audience,
            preview.recipient_user_id,
        ) == (
            "run",
            run_id,
            "requester",
            actor.user_id,
        )
        preview_event_id = preview.id

    own = await _snapshot(actor, authz, room.room_id)
    [item] = [item for item in own.items if item.kind == "result" and item.id == result_id]
    assert (item.status, item.body, item.can_publish) == ("preview", source.body, True)
    assert all(message.id != result_id for message in own.messages)
    other = await _snapshot(bystander, authz, room.room_id)
    assert all(
        entry.id != result_id and entry.body != source.body
        for entry in (*other.messages, *other.items)
    )
    assert str(result_id) not in other.model_dump_json()

    released = await _publish(
        actor,
        authz,
        room.room_id,
        _wire(room.room_id, room.assignment_id, result_id, uuid4()),
    )
    assert released[1]["value"]["resultId"] == str(result_id)
    async with TestSession() as db:
        original, published = await _events(db, room.room_id)
        assert (original.id, original.audience, original.recipient_user_id) == (
            preview_event_id,
            "requester",
            actor.user_id,
        )
        row = await db.get_one(RoomAssignmentResult, result_id)
        assert row.approved_receipt_id is not None and not row.was_room_safe
        assert (
            published.origin_kind,
            published.origin_id,
            published.audience,
            published.object_version,
        ) == (
            "publication",
            row.approved_receipt_id,
            "room",
            row.version,
        )

    shared = await _snapshot(bystander, authz, room.room_id)
    [message] = [message for message in shared.messages if message.id == result_id]
    assert (message.body, message.assignment_id) == (source.body, room.assignment_id)
    [item] = [item for item in shared.items if item.kind == "result" and item.id == result_id]
    assert (item.message_id, item.status, item.body, item.can_publish) == (
        result_id,
        "published",
        source.body,
        False,
    )
