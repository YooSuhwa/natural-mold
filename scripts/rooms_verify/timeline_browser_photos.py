"""Run the two-reader Room profile-photo check on the active isolated browser stack."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from ag_ui_acceptance.processes import command
from app.feature_settings import ROOM_PROFILE_PHOTOS
from room_http import checked

if TYPE_CHECKING:
    from timeline_browser import BrowserStack
    from timeline_browser_server import BrowserServer
    from work_fixtures import Role, WorkFixture


_COUNTS = {
    "accounts": 2,
    "viewports": 2,
    "visiblePhotos": 4,
    "distinctImages": 2,
    "policyDeniedDownloads": 4,
    "initialsFallbacks": 4,
    "restoredPhotos": 4,
    "configuredInitials": 4,
}


async def _profile(fixture: WorkFixture, role: Role) -> tuple[str | None, ...]:
    async with fixture.client(role) as client:
        profile = (await checked(client, "GET", "/api/auth/me", 200)).json()
    if (
        profile["id"] != fixture.identities.accounts[role]["id"]
        or profile["is_super_user"]
    ):
        raise AssertionError("R10 requires each viewer's own ordinary account")
    return tuple(
        profile[key]
        for key in ("display_name", "avatar_mode", "avatar_initials", "avatar_color")
    )


async def _photo_setting(fixture: WorkFixture) -> tuple[bool | None, bool]:
    async with fixture.client("manager") as admin:
        response = await checked(
            admin, "GET", f"/api/orgs/{fixture.org_id}/features", 200
        )
    (row,) = (
        entry
        for entry in response.json()["features"]
        if entry["key"] == ROOM_PROFILE_PHOTOS
    )
    return row["stored"], row["value"]


async def verify_browser_photos(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict[str, int | str]:
    sibling = await fixture.sibling_room()
    initial_profiles = await asyncio.gather(
        _profile(sibling, "requester"), _profile(sibling, "manager")
    )
    initial_setting = await _photo_setting(sibling)
    with TemporaryDirectory(dir=server.logs, prefix="r10-browser-") as private:
        # Credentials and the raw browser receipt stay inside the process-private exchange.
        exchange = Path(private) / "receipt.json"
        config = Path(private) / "config.json"
        config.write_text(
            json.dumps(
                {
                    "app_url": server.origin,
                    "api_url": stack.api_bases[0],
                    "second_api_url": stack.api_bases[1],
                    "org_id": str(sibling.org_id),
                    "room_id": str(sibling.room_id),
                    "requester": sibling.identities.accounts["requester"],
                    "manager": sibling.identities.accounts["manager"],
                    "exchange": str(exchange),
                }
            )
        )
        await asyncio.to_thread(
            command,
            "r10-browser",
            ["node", str(Path(__file__).with_suffix(".mjs")), str(config)],
            server.web,
            server.env,
            server.logs,
            timeout=360,
        )
        receipt = json.loads(exchange.read_bytes())
    expected = {"status": "passed", **_COUNTS}
    if receipt != expected:
        raise AssertionError(
            "R10 Chromium did not confirm both readers' photo and fallback states"
        )
    if initial_setting != await _photo_setting(sibling):
        raise AssertionError(
            "The browser changed the organization's original photo policy"
        )
    restored = await asyncio.gather(
        _profile(sibling, "requester"), _profile(sibling, "manager")
    )
    if initial_profiles != restored:
        raise AssertionError(
            "The browser changed the fixture members' profile settings"
        )
    (folder / "r10-profile-photos-browser.json").write_text(
        json.dumps(expected, indent=2) + "\n"
    )
    return expected
