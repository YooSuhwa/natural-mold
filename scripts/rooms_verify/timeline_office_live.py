"""Open real Rooms from the shipped gateways and verify their Office scenes."""

import asyncio
import os
import tempfile
from contextlib import suppress
from pathlib import Path

from timeline_office_gateway import office_browser
from timeline_office_live_directory import directory_fixtures
from timeline_office_live_roles import journey_fixture, switch_fixture
from timeline_office_live_seats import seat_fixture, staff_fixture
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture, build_fixture


async def _wait_for_browser_marker(path: Path) -> None:
    while not await asyncio.to_thread(path.exists):  # noqa: ASYNC110 -- cross-process marker.
        await asyncio.sleep(0.1)


async def _service_outage(stack: TimelineStack, control: Path) -> None:
    """Only the test process watching this private directory can interrupt its FGA proxy."""
    await _wait_for_browser_marker(control / "pause.request")
    previous = stack.denied_authz_calls
    async with stack.authorization_outage():
        (control / "pause.ready").touch()
        async with asyncio.timeout(150):
            await _wait_for_browser_marker(control / "resume.request")
    (control / "resume.ready").touch()
    if previous == stack.denied_authz_calls:
        raise AssertionError("No real authorization check reached the unavailable test service")


async def verify(fx: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    api = fx.api_base
    home, lifecycle = await directory_fixtures(api)
    journey = await journey_fixture(fx)
    observations = stack.logs / "observations"
    journey["representative_barrier"] = str(observations / "hold-browser-edit")
    journey["representative_started"] = str(observations / "browser-edit-entered")
    revocation = await journey_fixture(
        await build_fixture(api, "timeline", office=True), with_observer=False
    )
    sessions = await journey_fixture(
        await build_fixture(api, "timeline", office=True), with_observer=False
    )
    switches = await switch_fixture(api)
    staff = await staff_fixture(api)
    seats = await seat_fixture(api)
    perf = await seat_fixture(api, performance=True)
    stopped_gateway = f"http://127.0.0.1:{os.environ['ROOMS_OFFICE_STOPPED_PORT']}"
    with tempfile.TemporaryDirectory(prefix="office-control-", dir=stack.logs) as temp:
        control = Path(temp)
        options = {
            "stoppedOrigin": stopped_gateway,
            "shortTtlOrigin": stack.api_bases[1],
            "authorityControl": str(control),
        }
        fixtures = {
            "home": home,
            "lifecycle": lifecycle,
            "journey": journey,
            "revocation": revocation,
            "sessions": sessions,
            "switches": switches,
            "staff": staff,
            "seats": seats,
            "perf": perf,
            "options": options,
        }
        fault = asyncio.create_task(_service_outage(stack, control))
        try:
            evidence = await office_browser(
                "office-live",
                Path(__file__).with_name("office_live_browser.mjs"),
                output,
                fixtures,
                browser_timeout=3600,
                stopped_api=stack.api_bases[1],
            )
            if not (control / "resume.ready").exists():
                raise AssertionError("The Office browser did not complete its authority recovery")
            await fault
            return evidence
        finally:
            fault.cancel()
            with suppress(asyncio.CancelledError):
                await fault
