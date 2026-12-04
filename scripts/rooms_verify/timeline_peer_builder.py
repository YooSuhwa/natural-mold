"""An invited new agent can work for the manager without assuming the original author's identity."""

# ruff: noqa: S101 -- real browser commands must leave these exact durable rows.
from pathlib import Path
from uuid import UUID, uuid4

from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from sqlalchemy import select
from timeline_client import command, command_input
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    async with fx.client("requester") as user:
        source, _ = await command(
            user,
            fx.room_id,
            command_input(
                fx.room_id,
                "room_post",
                uuid4(),
                text="신규 룸 담당자가 필요한 요청",
                requestAgent=True,
            ),
        )
    evidence = await browser_probe(
        fx, stack, folder, "builder_return", [source["messageId"]], include_manager=True
    )
    async with fx.db() as db:
        assert not await db.scalar(
            select(RoomAssignment.id).where(RoomAssignment.request_id == UUID(source["requestId"]))
        )
        own = (
            await db.scalars(
                select(RoomRequest)
                .join(RoomMessage, RoomMessage.id == RoomRequest.message_id)
                .where(
                    RoomMessage.room_id == fx.room_id,
                    RoomMessage.reply_to_message_id == UUID(source["messageId"]),
                )
            )
        ).one()
        assert own.requester_user_id == UUID(fx.identities.accounts["manager"]["id"])
        work = (
            await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == own.id))
        ).one()
        assert work.agent_id == UUID(evidence["agent"])
    return {**evidence, "original_assignments": 0, "manager_assignments": 1}
