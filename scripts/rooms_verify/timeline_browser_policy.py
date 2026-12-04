"""Change real company policy and detector availability while both Room readers stay mounted."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from ag_ui_acceptance.processes import _exited, managed
from timeline_browser_server import production_web
from timeline_policy_detector import detector_outage

if TYPE_CHECKING:
    from subprocess import Popen

    from timeline_browser import BrowserStack
    from timeline_policy_config import CompanyPolicies
    from work_fixtures import WorkFixture


async def _step(process: Popen[bytes], control: Path, name: str) -> dict[str, int]:
    (control / f"{name}.go").touch(exist_ok=False)
    receipt = control / f"{name}.done"
    async with asyncio.timeout(150):
        while not receipt.is_file():
            if _exited(process, 0) and not receipt.is_file():
                raise RuntimeError(f"S14 Chromium exited during {name}")
            await asyncio.sleep(0.1)
    values = json.loads(receipt.read_bytes())
    # Browser evidence consists solely of counters; session data lives in the temporary tree.
    if (
        not isinstance(values, dict)
        or not values
        or not all(
            isinstance(key, str) and key.isidentifier() and type(value) is int and value >= 0
            for key, value in values.items()
        )
    ):
        raise AssertionError(f"Missing or invalid numeric S14 receipt during {name}")
    return values


async def verify_policy_browser(
    fixture: WorkFixture,
    stack: BrowserStack,
    output: Path,
    policies: CompanyPolicies,
    detector_url: str,
) -> dict[str, dict[str, int]]:
    """Observe both real browser sessions before and after each policy transition."""
    from timeline_policy_storage import durable_counts

    entry = (await policies.read()).configured
    if (
        entry.web_mode,
        entry.prohibit_original,
        entry.on_detection,
        entry.required_detector,
        entry.output_hold,
    ) != ("enforce", True, "redact", "kr_model", "complete"):
        raise ValueError("S14 Chromium expects a published strict Schift redact policy")
    phases = {}
    async with production_web() as server:
        with TemporaryDirectory(dir=server.logs, prefix="s14-browser-") as temp:
            control = Path(temp)
            state = control / "session.json"
            state.write_text(
                json.dumps(
                    {
                        "app_url": server.origin,
                        "api_url": stack.api_bases[0],
                        "second_api_url": stack.api_bases[1],
                        "org_id": str(fixture.org_id),
                        "room_id": str(fixture.room_id),
                        "agent_a": str(fixture.agent_a),
                        "requester": fixture.identities.accounts["requester"],
                        "manager": fixture.identities.accounts["manager"],
                        "control": str(control),
                        "failureReport": str(output / "policy-browser-failure.json"),
                    }
                )
            )
            state.chmod(0o600)
            argv = ["node", str(Path(__file__).with_suffix(".mjs")), str(state)]
            with managed("s14-chromium", argv, server.web, server.env, server.logs) as (process, _):
                try:
                    phases["redact"] = await _step(process, control, "redact")
                    await policies.publish("block")
                    before = await durable_counts(fixture)
                    phases["block"] = await _step(process, control, "block")
                    if await durable_counts(fixture) != before:
                        raise AssertionError("A refused browser post created durable work")
                    await policies.publish("enforce")
                    before = await durable_counts(fixture)
                    phases["prepare_outage"] = await _step(process, control, "prepare_outage")
                    with detector_outage(detector_url):
                        phases["outage"] = await _step(process, control, "outage")
                    if await durable_counts(fixture) != before:
                        raise AssertionError(
                            "A browser post created work during the detector outage"
                        )
                    phases["recover"] = await _step(process, control, "recover")
                    await policies.publish("off")
                    phases["legacy"] = await _step(process, control, "legacy")
                    await policies.publish("enforce")
                    phases["tighten"] = await _step(process, control, "tighten")
                    phases["close"] = await _step(process, control, "close")
                    if not await asyncio.to_thread(_exited, process, 10):
                        raise RuntimeError("S14 Chromium did not release its browser contexts")
                finally:
                    if (await policies.read()).configured != entry:
                        await policies.save(entry)
            if process.returncode:
                raise RuntimeError("S14 Chromium exited unsuccessfully")
    (output / "policy-browser.json").write_text(json.dumps(phases, indent=2) + "\n")
    return phases
