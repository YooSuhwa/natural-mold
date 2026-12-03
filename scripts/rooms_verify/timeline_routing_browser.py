"""Confirm and dismiss untargeted posts through the product composer and private work list."""

from pathlib import Path

from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    return await browser_probe(fx, stack, folder, "routing_choice", [], include_manager=True)
