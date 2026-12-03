"""Exercise receipt-backed read actions in the production Room viewport and Projects list."""

import asyncio
import json
import tempfile
from pathlib import Path

from ag_ui_acceptance.processes import command
from sqlalchemy import select
from timeline_browser_server import production_web
from timeline_client import post
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room import Room
from app.models.room_read import RoomReadPosition


async def verify(fixture: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    async with fixture.client("manager") as owner:
        ids = [
            (await post(owner, fixture.room_id, text))["messageId"]
            for text in ("첫 검토", "다음 검토")
        ]
    async with production_web() as server:
        evidence = folder / "read-browser.json"
        with tempfile.NamedTemporaryFile(mode="w", dir=server.logs) as private:
            json.dump(
                {
                    "app_url": server.origin,
                    "api_url": stack.api_bases[0],
                    "second_api_url": stack.api_bases[1],
                    "room": str(fixture.room_id),
                    "org_id": str(fixture.org_id),
                    "requester": fixture.identities.accounts["requester"],
                    "ids": ids,
                    "evidence": str(evidence),
                },
                private,
            )
            private.flush()
            await asyncio.to_thread(
                command,
                "read-browser",
                ["node", str(Path(__file__).with_suffix(".mjs")), private.name],
                server.web,
                server.env,
                server.logs,
                timeout=180,
            )
        result = json.loads(evidence.read_bytes())
    async with fixture.db() as db:
        actual = (
            await db.scalars(
                select(RoomReadPosition).where(
                    RoomReadPosition.room_id == fixture.room_id,
                    RoomReadPosition.thread_id.is_(None),
                )
            )
        ).one()
        assert actual.thread_id is None and not actual.pending
        assert actual.last_read_seq == await db.scalar(
            select(Room.journal_seq).where(Room.id == fixture.room_id)
        )
    return {**result, "durable_room_frontier_verified": True}
