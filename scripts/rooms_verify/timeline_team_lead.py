"""A manager selects a lead while the requester explicitly submits an aggregate handoff."""

from pathlib import Path

from timeline_handoff import verify as verify_handoff
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    return await verify_handoff(fx, stack, folder, browser=True, team_lead=True)
