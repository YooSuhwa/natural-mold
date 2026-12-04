"""Native, requester-only source records for Room wait and approval transitions."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import tenant_session
from app.models.approval_request import ApprovalRequest
from app.models.room import RoomMemberPeriod
from app.models.room_assignment_status import RoomAssignmentStatusOutbox
from app.models.room_journal import RoomEvent
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_assignment_status_journal import project_room_statuses
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_assignment_status_outbox import _actor, _anchor  # noqa: PLC2701


def _approval(
    db: Connection, ids: dict[str, UUID], *, source: str = "room", decider: UUID | None = None
) -> UUID:
    ident = uuid4()
    db.execute(
        insert(ApprovalRequest).values(
            id=ident,
            tenant_id=ids["tenants"],
            org_id=ids["organizations"],
            conversation_id=ids["conversations"],
            run_id=ids["conversation_runs"],
            interrupt_id=ident.hex,
            kind="tool",
            agent_id=ids["agents"],
            source=source,
            room_assignment_id=ids["room_assignments"] if source == "room" else None,
            subject_user_id=ids["users"],
            requester_user_id=ids["users"],
            decider_user_id=decider or ids["users"],
            args_digest="1" * 64,
            actions=[{"private": "only the decider may see the source action"}],
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    return ident


async def test_only_original_requester_sees_committed_native_wait_decisions(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as seed:
        ids = insert_work_graph(seed, lab.tenant_a)
        outsider = insert_work_graph(seed, lab.tenant_b)
        _anchor(seed, ids, "room")
        approval = _approval(seed, ids)
        _approval(seed, ids, source="chat")
        _approval(seed, ids, decider=outsider["users"])
    actor, room_id, wait_id = _actor(ids), ids["rooms"], ids["room_question_waits"]
    async with tenant_session(actor, maker=sessions) as db:
        wait = update(RoomQuestionWait).where(RoomQuestionWait.id == wait_id)
        await db.execute(
            wait.values(
                status="answered",
                decided_at=datetime.now(UTC),
                answer_encrypted="sensitive sealed field",
            )
        )
        await db.execute(wait.values(status="canceled", answer_encrypted=None))
        decision = update(ApprovalRequest).where(ApprovalRequest.id == approval)
        await db.execute(
            decision.values(
                status="edited",
                decided_at=datetime.now(UTC),
                decided_by=actor.user_id,
                decision_no=1,
                channel="inbox",
            )
        )
        await db.execute(decision.values(status="edited"))
        await db.commit()
        source = RoomAssignmentStatusOutbox
        transitions = await db.execute(
            select(source.origin_id, source.status, source.object_version)
            .where(source.room_id == room_id, source.origin_kind.in_(("wait", "approval")))
            .order_by(source.seq)
        )
        expected = [
            (wait_id, "pending", 1),
            (approval, "pending", 1),
            (wait_id, "answered", 2),
            (wait_id, "canceled", 3),
            (approval, "edited", 2),
        ]
        assert transitions.all() == expected
        await project_room_statuses(db, actor, room_id)
        await db.rollback()
        await project_room_statuses(db, actor, room_id)
        await db.commit()
        assert await project_room_statuses(db, actor, room_id) == 0
        events = list(
            await db.scalars(
                select(RoomEvent)
                .where(
                    RoomEvent.room_id == room_id,
                    RoomEvent.kind.in_(("wait.status", "approval.status")),
                )
                .order_by(RoomEvent.seq)
            )
        )
        assert [(e.origin_id, e.status, e.object_version) for e in events] == expected
        assert all(
            e.request_id == ids["room_requests"]
            and e.assignment_id == ids["room_assignments"]
            and e.audience == "requester"
            and e.recipient_user_id == actor.user_id
            and e.wait_reason == ("approval" if e.origin_id == approval else "question")
            and e.message_id is None
            and e.message_version is None
            for e in events
        )


async def test_delayed_private_wait_does_not_follow_requester_into_new_period(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as db:
        ids = insert_work_graph(db, lab.tenant_a)
        _anchor(db, ids, "room")
        db.execute(
            update(RoomMemberPeriod)
            .where(RoomMemberPeriod.id == ids["room_member_periods"])
            .values(ended_at=datetime.now(UTC))
        )
        db.execute(
            insert(RoomMemberPeriod).values(
                room_id=ids["rooms"],
                tenant_id=ids["tenants"],
                org_id=ids["organizations"],
                user_id=ids["users"],
                confirmed_sources={"owner": None},
            )
        )
    actor = _actor(ids)
    async with tenant_session(actor, maker=sessions) as db:
        await project_room_statuses(db, actor, ids["rooms"])
        await db.commit()
        assert (
            await db.scalar(
                select(RoomEvent.id).where(
                    RoomEvent.room_id == ids["rooms"],
                    RoomEvent.origin_id == ids["room_question_waits"],
                )
            )
            is None
        )
