"""Exercise an owner-enrolled Room hook and an unattended one-time schedule on two replicas."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from room_http import checked
from sqlalchemy import select
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.conversation_run import ConversationRun
from app.models.organization import Organization
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.room_automation import RoomAutomation, RoomAutomationEvent
from app.authz.conversation_agent_checks import current_authz
from app.services.room_automations import fire
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun


async def settled(fx: WorkFixture, source: str) -> tuple[UUID, UUID]:
    async with asyncio.timeout(100):
        while True:
            async with fx.db("manager") as db:
                rows = (
                    await db.execute(
                        select(RoomRequest.id, RoomAssignment.status, ConversationRun)
                        .select_from(RoomAutomationEvent)
                        .join(
                            RoomRequest,
                            RoomRequest.automation_event_id == RoomAutomationEvent.id,
                        )
                        .join(
                            RoomAssignment, RoomAssignment.request_id == RoomRequest.id
                        )
                        .outerjoin(
                            RoomAssignmentRun,
                            RoomAssignmentRun.assignment_id == RoomAssignment.id,
                        )
                        .outerjoin(
                            ConversationRun,
                            ConversationRun.id == RoomAssignmentRun.run_id,
                        )
                        .where(RoomAutomationEvent.automation_id == UUID(source))
                    )
                ).all()
                if rows:
                    assert len(rows) == 1, (
                        "Each automation occurrence must produce one run"
                    )
                    root, status, run = rows[0]
                    assert status not in {"failed", "blocked", "cancelled"}, (
                        status,
                        (run.status, run.error_code, (run.error_message or "")[:160])
                        if run
                        else None,
                    )
                    if status == "completed":
                        assert (
                            run is not None
                            and run.run_source == "TRIGGER"
                            and run.invoker_type == "schedule"
                        )
                        assert (
                            run.resource_owner_user_id
                            == run.credential_subject_user_id
                            == fx.manager_id
                        )
                        return root, run.id
            await asyncio.sleep(0.3)


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    try:
        return await check_triggers(fx, stack)
    except Exception:
        # Retain only application filenames, line numbers and functions from synthetic-service traces.
        frames = []
        for log in stack.logs.glob("*.log"):
            if log.name == "timeline.log":
                continue
            matches = re.findall(
                r'File "[^"]*/(app/[^"]+)", line (\d+), in (\w+)',
                log.read_text(errors="replace"),
            )
            frames.extend(
                f"{log.name} {file}:{line} {func}" for file, line, func in matches[-25:]
            )
        (_folder / "failure-frames.txt").write_text("\n".join(frames))
        raise


async def check_triggers(fx: WorkFixture, stack: TimelineStack) -> dict:
    path = f"/api/rooms/{fx.room_id}/automations"
    body = dict(
        name="Webhook",
        instruction="E2E_ROOM_HANDOFF_STABLE",
        kind="webhook",
        agent_id=str(fx.agent_a),
        max_cost_usd="1.00",
        allowed_credential_ids=[],
    )
    async with fx.client("manager") as manager, fx.client("outsider") as outsider:
        await checked(outsider, "GET", path, 404)
        await checked(
            manager, "POST", path, 404, json={**body, "agent_id": str(fx.agent_b)}
        )
        await checked(
            manager,
            "POST",
            path,
            409,
            json={**body, "allowed_credential_ids": [str(uuid4())]},
        )
        created = (await checked(manager, "POST", path, 201, json=body)).json()
        trigger = created["automation"]["id"]
        hook = f"/hooks/rooms/{trigger}"
        signal = {"event_id": "delivery-1"}
        headers = {"Authorization": "Bearer " + created["token"]}
        async with (
            httpx.AsyncClient(
                base_url=stack.api_bases[0], timeout=25, trust_env=False
            ) as first,
            httpx.AsyncClient(
                base_url=stack.api_bases[1], timeout=25, trust_env=False
            ) as second,
        ):
            await checked(first, "POST", hook, 404, json=signal)
            receipts = await asyncio.gather(
                *(
                    checked(client, "POST", hook, 202, headers=headers, json=signal)
                    for client in (first, second)
                )
            )
            assert receipts[0].json() == receipts[1].json()
            root, run = await settled(fx, trigger)
            assert str(root) == receipts[0].json()["request_id"]
            await checked(manager, "POST", path + f"/{trigger}/stop", 200)
            await checked(
                second,
                "POST",
                hook,
                404,
                headers=headers,
                json={"event_id": "after-revoke"},
            )
        scheduled = (
            await checked(
                manager,
                "POST",
                path,
                201,
                json={
                    **body,
                    "name": "Schedule",
                    "kind": "schedule",
                    "schedule": {
                        "kind": "once",
                        "config": {
                            "at": (datetime.now(UTC) + timedelta(seconds=3)).isoformat()
                        },
                    },
                },
            )
        ).json()["automation"]["id"]
    _, scheduled_run = await settled(fx, scheduled)
    assert scheduled_run != run
    async with fx.client("manager") as manager:
        history = (await checked(manager, "GET", path + "/occurrences", 200)).json()
        assert {h["automation_id"] for h in history} == {trigger, scheduled}
        async with fx.db("manager") as db:
            original = await db.get_one(RoomAutomation, UUID(scheduled))
            assert original.schedule is not None
            due = datetime.fromisoformat(original.schedule["config"]["at"]).astimezone(
                UTC
            )
            replay = await fire(
                db,
                fx.actor("manager"),
                UUID(scheduled),
                due.isoformat(),
                current_authz(),
                scheduled=due,
            )
            await db.commit()
            assert str(replay.occurrence_id) == next(
                h["occurrence_id"] for h in history if h["automation_id"] == scheduled
            )
        paused = (
            await checked(
                manager,
                "POST",
                path,
                201,
                json={
                    **body,
                    "kind": "schedule",
                    "schedule": {
                        "kind": "once",
                        "config": {
                            "at": (datetime.now(UTC) + timedelta(seconds=8)).isoformat()
                        },
                    },
                },
            )
        ).json()["automation"]["id"]
        await checked(manager, "POST", path + f"/{paused}/stop", 200)
        active = (await checked(manager, "POST", path, 201, json=body)).json()
        async with httpx.AsyncClient(
            base_url=stack.api_bases[1], trust_env=False
        ) as external:
            address = "/hooks/rooms/" + active["automation"]["id"]
            auth = {"Authorization": "Bearer " + active["token"]}
            async with fx.db("manager") as db:
                org = await db.get_one(Organization, fx.org_id)
                previous = org.settings
                org.settings = with_feature(previous or {}, PROJECTS_ROOMS, False)
                await db.commit()
            try:
                await checked(
                    external,
                    "POST",
                    address,
                    403,
                    headers=auth,
                    json={"event_id": "disabled"},
                )
            finally:
                async with fx.db("manager") as db:
                    org = await db.get_one(Organization, fx.org_id)
                    org.settings = previous
                    await db.commit()
            await checked(manager, "POST", f"/api/rooms/{fx.room_id}/archive", 200)
            await checked(
                external,
                "POST",
                address,
                403,
                headers=auth,
                json={"event_id": "archived"},
            )
        await asyncio.sleep(9)
        async with fx.db("manager") as db:
            events = list(
                await db.scalars(
                    select(RoomAutomationEvent.id).where(
                        RoomAutomationEvent.room_id == fx.room_id
                    )
                )
            )
            assert len(events) == 2
    return {
        "fixed_owner_runs": 2,
        "deduplicated_concurrent_deliveries": 2,
        "per_user_denied": True,
        "unlisted_connection_denied": True,
        "revoked_webhook_denied": True,
        "schedule_completed_without_browser": True,
        "replayed_schedule_same_occurrence": True,
        "new_requests_after_pause_org_stop_archive_or_revocation": 0,
    }
