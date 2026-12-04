"""Check two tabs receiving queued read receipts in reverse order."""

from pathlib import Path

from sqlalchemy import select
from timeline_client import post
from timeline_read_browser import browser_probe
from timeline_reads import _state
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room import Room


async def verify(fixture: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    ids = []
    async with fixture.client("manager") as author:
        for index in range(42):
            text = f"검토 의견 {index + 1}\n" + "검토할 내용\n" * 3
            ids.append((await post(author, fixture.room_id, text))["messageId"])
    counts = await browser_probe(fixture, stack, folder, "read_tabs_browser", [ids[4], ids[-3]])
    async with fixture.db() as db:
        last = await db.scalar(select(Room.journal_seq).where(Room.id == fixture.room_id))
    assert await _state(fixture) == (last, [])
    return {**counts, "confirmed_durable_frontier": True}
