"""Command replays expose finite references and journal rows hold only projection metadata."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ValidationError
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.services.room_journal import finish_command


def test_room_journal_events_have_only_reviewed_reference_and_state_columns() -> None:
    assert set(RoomEvent.__table__.columns.keys()) == {
        "id",
        "tenant_id",
        "org_id",
        "room_id",
        "created_at",
        "seq",
        "origin_kind",
        "origin_id",
        "ordinal",
        "frame",
        "kind",
        "audience",
        "recipient_user_id",
        "message_id",
        "message_version",
        "request_id",
        "assignment_id",
        "policy_version",
        "object_version",
        "status",
        "wait_reason",
        "attempt_no",
        "is_current",
    }


@pytest.mark.parametrize(
    "result",
    [
        {"messageId": "uninspected text"},
        {"assignmentIds": [str(uuid4()), {"body": "uninspected text"}]},
        {"workStatus": "uninspected text"},
        {"messageVersion": True},
        {"runId": str(uuid4())},
        {"conversationId": str(uuid4())},
        {"checkpointId": str(uuid4())},
        {"body": "uninspected text"},
    ],
)
async def test_unsupported_receipt_results_stay_out_of_the_command(
    db: AsyncSession, result: dict[str, object]
) -> None:
    receipt = RoomCommandReceipt()
    with pytest.raises(ValidationError) as denied:
        await finish_command(db, receipt, result)
    assert denied.value.code == "ROOM_JOURNAL_INVALID"
    assert receipt.result is None
