"""Create a builder from a Room work item and follow its private return session in Chromium."""

from pathlib import Path

from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    return await browser_probe(fx, stack, folder, "builder_return", [], include_manager=True)
