"""Verify central Room and thread entry in a 10,000-message synthetic Room."""

from pathlib import Path

from timeline_restore_browser import verify_size
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fixture: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    return await verify_size(fixture, stack, folder, 10_000)
