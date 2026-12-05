"""In the isolated revision, own two product APIs and verify one timeline scenario."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import signal
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from app.agent_runtime.checkpointer import init_checkpointer, shutdown_checkpointer
from app.authz.runtime import authz_runtime
from app.config import settings
from fastapi import FastAPI
from room_http import checked
from timeline_stack import TimelineStack
from work_fixtures import build_fixture


async def _preflight(stack: TimelineStack, fixture: Any) -> dict:
    from dataclasses import replace

    owners = []
    for url in stack.api_bases:
        peer = replace(fixture, api_base=url)
        async with peer.client("requester") as member, peer.client("outsider") as outsider:
            room = (await checked(member, "GET", f"/api/rooms/{peer.room_id}", 200)).json()
            owners.append(room["owner_user_id"])
            await checked(outsider, "GET", f"/api/rooms/{peer.room_id}", 404)
    if (
        owners != [str(fixture.manager_id)] * 2
        or len({entry["pid"] for entry in stack.history}) != 2
    ):
        raise AssertionError("Two distinct API processes must serve the same confirmed Room")
    return {
        "application_processes": 2,
        "member_reads": 2,
        "outsider_denials": 2,
        "worker_capabilities": stack.worker.history[-1]["heartbeat_types"],
    }


async def run_case(stack: TimelineStack, folder: Path, case: str, policy: str) -> dict:
    fixture = await build_fixture(stack.api_bases[0], "timeline", office=case.startswith("office_"))
    if case == "preflight":
        return await _preflight(stack, fixture)
    if case == "cohort" or case.startswith("performance"):
        from timeline_cohort import open_cohort

        async with open_cohort(
            fixture,
            api_urls=stack.api_bases,
            reader_count=10 if case == "performance-smoke" else 100,
        ) as cohort:
            if case == "cohort":
                return {
                    "ordinary_accounts": len(cohort.readers),
                    "room_shards": len(cohort.sharded_room_ids),
                    "own_conversations": len({reader.conversation_id for reader in cohort.readers}),
                    "separate_tenant": cohort.other_tenant.tenant_id != cohort.control.tenant_id,
                }
            if case == "performance-control":
                from timeline_performance import verify_control as probe
            elif case == "performance-tabs":
                from timeline_performance import verify_tabs as probe
            elif case == "performance-hot":
                from timeline_performance import verify_hot as probe
            elif case == "performance-smoke":
                from timeline_performance import verify_smoke as probe
            else:
                from timeline_performance import verify as probe
            if case == "performance-control" and policy == "off":
                return await probe(fixture, stack, folder, cohort=cohort, policy=policy)
            from app.schemas.conversation_gate import ConversationGateConfig
            from timeline_policy_config import company_policies

            async with company_policies(fixture) as policies:
                await policies.save(
                    ConversationGateConfig(
                        web_mode="enforce" if policy == "enforce" else "off",
                        required_detector="common",
                        prohibit_original=policy == "enforce",
                        on_detection="redact",
                    )
                )
                return await probe(fixture, stack, folder, cohort=cohort, policy=policy)
    module = importlib.import_module(f"timeline_{case}")
    return await module.verify(fixture, stack, folder)


async def run(folder: Path, case: str, policy: str) -> None:
    with ExitStack() as fixtures:
        if case == "policy":
            from timeline_policy import detector_sidecar

            url = fixtures.enter_context(detector_sidecar())
            os.environ.update(ROOMS_S14_DETECTOR_URL=url, GUARDRAIL_PII_MODEL_URL=url)
            settings.guardrail_pii_model_url = url
        observe = case.startswith("performance") or case in ("faults", "policy")
        stack = TimelineStack(observe=observe)
        report: dict[str, Any] = {
            "status": "failed",
            "scenario": case,
            "policy": policy,
            "replicas": stack.history,
            "worker": stack.worker.history,
        }
        verified = False
        try:
            async with stack.authority(faultable=case in ("faults", "policy", "office_live")):
                # Concurrent first-start seeding is outside the observation test.
                await stack.start_replica(0)
                await stack.start_replica(
                    1,
                    environment=(
                        {"PROJECTS_ROOMS_ENABLED": "false", "ACCESS_TOKEN_EXPIRE_MINUTES": "1"}
                        if case == "office_live"
                        else None
                    ),
                )
                async with authz_runtime(FastAPI()):
                    await init_checkpointer(settings.database_url_sync, min_size=1, max_size=2)
                    try:
                        if case in (
                            "policy",
                            "browser",
                            "office_live",
                            "peer_parallel_browser",
                            "peer_cancel",
                            "peer_late",
                        ):
                            from timeline_policy_worker import start_policy_worker

                            await start_policy_worker(stack.worker)
                        else:
                            await stack.worker.start()
                        evidence = await run_case(stack, folder, case, policy)
                        if not isinstance(evidence, dict) or not evidence:
                            raise AssertionError(f"{case} returned an empty receipt")
                        report["evidence"] = evidence
                    finally:
                        await shutdown_checkpointer()
            verified = True
        finally:
            await stack.close()
            report["processes_stopped"] = all(
                x.get("stopped") for x in [*stack.history, *stack.worker.history]
            )
            if verified and report["processes_stopped"]:
                report["status"] = "passed"
            (folder / "scenario.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":

    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    asyncio.run(run(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
