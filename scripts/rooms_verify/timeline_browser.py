"""Drive two signed-in browsers through the real Room timeline and reconcile their work in PG."""

# ruff: noqa: S101 -- the database and browser assertions are the acceptance contract.
from __future__ import annotations

import asyncio
import json
import re
import tempfile
from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from ag_ui_acceptance.processes import command
from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.agent_image_paths import agent_image_dir
from PIL import Image
from room_http import checked, give, roster
from sqlalchemy import select
from timeline_answer_browser import verify_answer_browser, verify_inline_answer_browser
from timeline_browser_clock import verify_browser_approval
from timeline_browser_delete_work import verify_browser_delete_work
from timeline_browser_followup import verify_browser_followup
from timeline_browser_photos import verify_browser_photos
from timeline_browser_progress import verify_browser_progress
from timeline_browser_result_reply import verify_browser_result_reply
from timeline_browser_server import production_web

if TYPE_CHECKING:
    from work_fixtures import Role, WorkFixture


class BrowserStack(Protocol):
    logs: Path

    @property
    def api_bases(self) -> tuple[str, str]: ...


def _fixture_agent_photo(agent_id: UUID) -> Path:
    # Fixture assets use the same disposable storage and format as generated agent pictures.
    # The measured path is the real authenticated Room avatar endpoint in Chromium.
    root = agent_image_dir()
    assert root == Path(settings.data_root).resolve() / "agents"
    assert root.parent.parent.name == "services"
    path = root / str(agent_id) / "avatar.png"
    path.parent.mkdir(parents=True, exist_ok=False)
    Image.new("RGB", (32, 32), "gold").save(path, "PNG")
    return path


async def _same_agent_images(fixture: WorkFixture, agent_b: str) -> None:
    twins: tuple[tuple[UUID, Role], ...] = (
        (fixture.agent_a, "manager"),
        (UUID(agent_b), "requester"),
    )
    for agent_id, owner in twins:
        path = await asyncio.to_thread(_fixture_agent_photo, agent_id)
        async with fixture.db(owner) as db:
            agent = await db.get(Agent, agent_id)
            assert agent is not None
            assert agent.image_path is None
            agent.image_path = str(path)


async def _roster(fixture: WorkFixture) -> str:
    async with fixture.client("requester") as requester, fixture.client("manager") as manager:
        agent_a = str(fixture.agent_a)
        await checked(manager, "PUT", f"/api/agents/{agent_a}", 200, json={"name": "조사"})
        await checked(manager, "PUT", f"/api/agents/{fixture.agent_c}", 200, json={"name": "검토"})
        room = f"/api/rooms/{fixture.room_id}"
        await checked(
            manager, "PATCH", f"{room}/agents/{agent_a}", 200, json={"role": "researcher"}
        )
        caps = f"/api/orgs/{fixture.org_id}/capabilities"
        directory = await checked(manager, "GET", caps, 200)
        await checked(
            manager,
            "PUT",
            caps,
            200,
            headers={"If-Match": directory.headers["ETag"]},
            json={
                "principal": {"type": "user", "id": str(fixture.requester_id)},
                "capabilities": ["cap_create_agent"],
            },
        )
        agent_b = (
            await checked(
                requester,
                "POST",
                "/api/agents",
                201,
                json={
                    "name": "조사",
                    "model_id": str(fixture.identities.model_id),
                    "identity_mode": "fixed",
                    "system_prompt": "요청에 답하는 검수용 조사 담당자입니다.",
                },
            )
        ).json()["id"]
        await give(requester, "agent", agent_b, "user", str(fixture.manager_id), "consumer")
        await checked(
            manager, "POST", f"{room}/agents", 201, json={"agent_id": agent_b, "role": "reviewer"}
        )
        for client in (requester, manager):
            members = await roster(client, str(fixture.room_id))
            twins = {
                (a["agent_id"], a["role"])
                for a in members["agents"]
                if a["agent_id"] in (agent_a, agent_b)
            }
            assert twins == {(agent_a, "researcher"), (agent_b, "reviewer")}
        for owner, agent in ((manager, agent_a), (requester, agent_b)):
            resource = (await checked(owner, "GET", f"/api/agents/{agent}", 200)).json()
            assert resource["name"] == "조사"
            assert resource["image_url"] is None
            assert resource["identity_mode"] == "fixed"
        return agent_b


async def _reconcile(fixture: WorkFixture, browser: dict[str, Any], agent_b: str) -> dict:
    direct = [UUID(value) for value in browser["assignments"]["directMessageIds"]]
    assert len(set(direct)) == 2
    async with fixture.db() as db:
        rows = (
            await db.execute(
                select(
                    RoomRequest.message_id,
                    RoomRequest.requester_user_id,
                    RoomAssignment.agent_id,
                    RoomAssignment.id,
                    RoomAssignment.input_version,
                    ConversationRun.started_at,
                    ConversationRun.completed_at,
                    ConversationRun.status,
                )
                .select_from(RoomRequest)
                .join(RoomAssignment, RoomAssignment.request_id == RoomRequest.id)
                .join(RoomAssignmentRun, RoomAssignmentRun.assignment_id == RoomAssignment.id)
                .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
                .where(RoomRequest.room_id == fixture.room_id)
            )
        ).all()
        # All other posts, ordinary replies, moderation, refresh and reconnect are zero-run writes.
        assert len(rows) == 2
        assert {(r.message_id, r.requester_user_id, r.agent_id, r.status) for r in rows} == {
            (direct[0], fixture.requester_id, fixture.agent_a, "completed"),
            (direct[1], fixture.manager_id, UUID(agent_b), "completed"),
        }
        assert {str(row.id) for row in rows} == set(browser["assignments"]["assignmentIds"])
        # The author edits the long-running request to version two before it completes.
        assert all(row.input_version == 1 for row in rows)
        assert all(row.started_at and row.completed_at for row in rows)
        assert max(row.started_at for row in rows) < min(row.completed_at for row in rows)
        requests = (
            await db.scalars(select(RoomRequest.id).where(RoomRequest.room_id == fixture.room_id))
        ).all()
        assert len(requests) == 2
    return {"direct_requests": 2, "overlapping_physical_runs": 2, "other_requests": 0}


async def verify(fixture: WorkFixture, stack: BrowserStack, output: Path) -> dict:
    folder = output / "browser"
    folder.mkdir(mode=0o700)
    sibling = await fixture.sibling_room()
    agent_b = await _roster(fixture)
    await _same_agent_images(fixture, agent_b)
    with BytesIO() as image:
        Image.new("RGB", (32, 32), "teal").save(image, format="PNG")
        async with fixture.client("outsider") as outsider:
            profile = await checked(
                outsider,
                "POST",
                "/api/auth/me/avatar-image",
                200,
                files={"file": ("member.png", image.getvalue(), "image/png")},
            )
            assert profile.json()["avatar_mode"] == "image"
    state = {
        "api_url": stack.api_bases[0],
        "second_api_url": stack.api_bases[1],
        "org_id": str(fixture.org_id),
        "room_id": str(fixture.room_id),
        "sibling_id": str(sibling.room_id),
        "agent_a": str(fixture.agent_a),
        "agent_b": agent_b,
        "literal_target_id": str(fixture.agent_c),
        "output": str(folder),
        "edit_barrier": str(stack.logs / "observations" / "hold-browser-edit"),
        "short_barrier": str(stack.logs / "observations" / "hold-browser-short"),
        "short_started": str(stack.logs / "observations" / "browser-short-entered"),
        "edit_started": str(stack.logs / "observations" / "browser-edit-entered"),
        **fixture.identities.accounts,
    }
    async with production_web() as server:
        state["app_url"] = server.origin
        with tempfile.NamedTemporaryFile(
            mode="w", dir=server.logs, prefix="timeline-browser-"
        ) as private:
            json.dump(state, private)
            private.flush()
            try:
                await asyncio.to_thread(
                    command,
                    "timeline-browser",
                    ["node", str(Path(__file__).with_suffix(".mjs")), private.name],
                    server.web,
                    server.env,
                    server.logs,
                    timeout=480,
                )
            finally:
                from timeline_policy_worker import observed

                counts = Counter(row["kind"] for row in observed(stack.logs / "observations"))
                (folder / "worker-counts.json").write_text(json.dumps(counts, indent=2) + "\n")
        browser = json.loads((folder / "timeline-browser.json").read_bytes())
        assert browser["status"] == "passed"
        database = await _reconcile(fixture, browser, agent_b)
        (folder / "direct-database.json").write_text(json.dumps(database, indent=2) + "\n")
        evidence = {"browser": browser, "database": database}
        statuses: dict[str, str] = {}
        failures = []
        sites: dict[str, list[str]] = {}
        for name, check in (
            ("r13_followup", verify_browser_followup),
            ("r13_result_reply", verify_browser_result_reply),
            ("s15_approval", verify_browser_approval),
            ("r33_answers", verify_answer_browser),
            ("r10_photos", verify_browser_photos),
            ("r19_delete_active", verify_browser_delete_work),
            ("r11_inline_answer", verify_inline_answer_browser),
            ("r11_checked_progress", verify_browser_progress),
        ):
            try:
                evidence[name] = await check(fixture, stack, server, folder)
                statuses[name] = "passed"
            except Exception as exc:
                failures.append(exc)
                statuses[name] = type(exc).__name__
                sites[name] = sorted(set(re.findall(r"[\w-]+\.mjs:\d+", str(exc))))
                (folder / "browser-failure-sites.json").write_text(
                    json.dumps(sites, indent=2) + "\n"
                )
            (folder / "additional-checks.json").write_text(json.dumps(statuses, indent=2) + "\n")
        if failures:
            raise ExceptionGroup("Room browser acceptance checks failed", failures)
    return evidence
