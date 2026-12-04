"""Compare the internal recipient decision with ordinary HTTP readers across memberships."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this scenario.

from __future__ import annotations

import asyncio
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING
from uuid import UUID

from room_http import checked, give, revoke
from sqlalchemy import select
from work_target_delivery import attempts
from work_visibility_files import prepare_file_controls, verify_file_controls

from app.authz.room_work_audience import (
    RoomAssignmentSummaryAudience,
    RoomPostAudience,
    RoomRunDetailAudience,
    RoomWaitAudience,
    require_room_work_audience,
)
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun

if TYPE_CHECKING:
    from work_fixtures import Role, WorkFixture
    from work_processes import WorkProcesses


@dataclass(frozen=True)
class Material:
    post: UUID
    request: UUID
    assignment: UUID
    run: UUID
    approval: UUID
    conversation: UUID

    def targets(self) -> dict:
        return {
            "public_post": RoomPostAudience(self.post),
            "assignment_summary": RoomAssignmentSummaryAudience(self.request, self.assignment),
            "requester_wait": RoomWaitAudience(
                self.request, self.assignment, self.approval, "approval"
            ),
            "run_detail": RoomRunDetailAudience(self.request, self.assignment, self.run),
        }


async def material(fx: WorkFixture, workers: WorkProcesses, post: UUID) -> Material:
    # Admission chooses an execution host once. Register the real worker before
    # submitting the request whose private detail is exercised by this scenario.
    await workers.start()
    trigger = await fx.approved(agent_ids=[fx.agent_a])
    request = await fx.admit(trigger, [fx.agent_a])
    query = (
        select(
            RoomAssignment.id,
            ConversationRun.id,
            ApprovalRequest.id,
            ConversationRun.conversation_id,
        )
        .select_from(RoomAssignment)
        .join(RoomAssignmentRun, RoomAssignmentRun.assignment_id == RoomAssignment.id)
        .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
        .join(ApprovalRequest, ApprovalRequest.run_id == ConversationRun.id)
        .where(
            RoomAssignment.request_id == request.id,
            RoomAssignment.room_id == fx.room_id,
            RoomAssignment.is_current,
            RoomAssignment.status == "waiting",
            RoomAssignment.wait_reason == "approval",
            ApprovalRequest.room_assignment_id == RoomAssignment.id,
            ApprovalRequest.requester_user_id == fx.requester_id,
            ApprovalRequest.status == "pending",
            ConversationRun.status == "interrupted",
            ConversationRun.worker_instance_id.is_not(None),
        )
    )
    # The SQL observer finds physical IDs for the assertions. All reader decisions below
    # go through the product audience policy or authenticated HTTP API.
    try:
        async with asyncio.timeout(120):
            while True:
                async with fx.db() as db:
                    row = (await db.execute(query)).one_or_none()
                if row:
                    return Material(post, request.id, *row)
                await asyncio.sleep(0.25)
    except TimeoutError:
        rounds = await attempts(fx, request.id)
        statuses = [(attempt.status, attempt.outcome, attempt.run_status) for attempt in rounds]
        raise AssertionError(
            f"Visibility fixture did not reach its worker approval: {statuses}"
        ) from None


async def eligible(
    fx: WorkFixture,
    role: Role,
    room_id: UUID,
    targets: dict,
    expected: set[str],
) -> UUID | None:
    periods = set()
    allowed = set()
    for name, target in targets.items():
        async with fx.db(role) as db:
            try:
                result = await require_room_work_audience(db, fx.actor(role), room_id, target)
            except AppError as exc:
                # An outage or malformed probe is not observed reader isolation.
                if exc.status != 404:
                    raise
                continue
        assert {f.name for f in fields(result)} == {"kind", "member_period_id"}
        assert isinstance(result.member_period_id, UUID)
        assert (
            result.kind
            == {
                RoomPostAudience: "post",
                RoomAssignmentSummaryAudience: "assignment_summary",
                RoomWaitAudience: "wait",
                RoomRunDetailAudience: "run_detail",
            }[type(target)]
        )
        periods.add(result.member_period_id)
        allowed.add(name)
    assert allowed == expected, f"{role} received {sorted(allowed)}, expected {sorted(expected)}"
    assert len(periods) == int(bool(expected)), (
        "Recipient checks disagreed about current membership"
    )
    return next(iter(periods), None)


async def http_views(
    fx: WorkFixture,
    role: Role,
    item: Material,
    *,
    member: bool,
    decision_visible: bool,
) -> None:
    async with fx.client(role) as client:
        await checked(client, "GET", f"/api/rooms/{fx.room_id}", 200 if member else 404)
        await checked(client, "GET", f"/api/conversations/{item.conversation}", 404)
        inbox = (
            await checked(client, "GET", "/api/approvals", 200, params={"status": "pending"})
        ).json()
        rows = [row for row in inbox["items"] if row["id"] == str(item.approval)]
        assert len(rows) == int(decision_visible)
        if rows:
            assert rows[0]["room_id"] == str(fx.room_id)
            assert rows[0]["assignment_id"] == str(item.assignment)
            assert rows[0]["conversation_id"] is None
            assert str(item.run) not in str(rows[0])


async def personal_agent_activity(fx: WorkFixture, role: Role) -> dict:
    ids = {str(fx.agent_a), str(fx.agent_b), str(fx.agent_c)}
    async with fx.client(role) as client:
        activity = {}
        for screen in ("/api/agents", "/api/agents/summary"):
            rows = (await checked(client, "GET", screen, 200)).json()
            entries = [
                (
                    item["id"],
                    "last_used_at" in item,
                    item.get("last_used_at"),
                    item["unread_count"],
                )
                for item in rows
                if item["id"] in ids
            ]
            assert {item[0] for item in entries} == ids
            activity[screen] = entries
        detail = (await checked(client, "GET", f"/api/agents/{fx.agent_a}", 200)).json()
        activity["detail_unread"] = detail["unread_count"]
    return activity


async def verify(fixture: WorkFixture, workers: WorkProcesses) -> dict:
    fx = fixture
    public = {"public_post", "assignment_summary"}
    private = {"requester_wait", "run_detail"}
    activity_before = {
        role: await personal_agent_activity(fx, role) for role in ("requester", "manager")
    }
    post = await fx.approved(agent_ids=[])
    first = await material(fx, workers, post)
    for role in ("requester", "manager"):
        assert await personal_agent_activity(fx, role) == activity_before[role]
    targets = first.targets()
    controls = await prepare_file_controls(fx, first.conversation)
    files_before = await verify_file_controls(fx, controls)

    original_period = await eligible(fx, "requester", fx.room_id, targets, public | private)
    manager_period = await eligible(fx, "manager", fx.room_id, targets, public)
    await eligible(fx, "outsider", fx.room_id, targets, set())
    assert original_period != manager_period
    await http_views(fx, "requester", first, member=True, decision_visible=True)
    await http_views(fx, "manager", first, member=True, decision_visible=False)
    await http_views(fx, "outsider", first, member=False, decision_visible=False)

    other = await fx.other_room()
    other_post = RoomPostAudience(await other.approved(agent_ids=[], role="manager"))
    for role in ("requester", "manager"):
        await eligible(other, role, other.room_id, {"public_post": other_post}, {"public_post"})
        await eligible(fx, role, fx.room_id, {"public_post": other_post}, set())
        await eligible(other, role, fx.room_id, targets, set())
        async with other.client(role) as client:
            await checked(client, "GET", f"/api/rooms/{fx.room_id}", 404)
            await checked(client, "GET", f"/api/rooms/{other.room_id}", 200)

    # A newly joined non-requester can read retained shared history without access to
    # the agent itself, the original wait, its internal run, or its private file.
    async with fx.client("manager") as manager:
        newcomer_grant = await give(
            manager, "room", str(fx.room_id), "user", str(fx.outsider_id), "member"
        )
    await eligible(fx, "outsider", fx.room_id, targets, public)
    await http_views(fx, "outsider", first, member=True, decision_visible=False)
    async with fx.client("manager") as manager:
        await revoke(manager, newcomer_grant)
        await revoke(manager, fx.room_grant_id)
    await eligible(fx, "requester", fx.room_id, targets, set())
    await eligible(fx, "outsider", fx.room_id, targets, set())
    await http_views(fx, "requester", first, member=False, decision_visible=False)
    assert await eligible(fx, "manager", fx.room_id, targets, public) == manager_period
    away = {"public_post": RoomPostAudience(await fx.approved(agent_ids=[], role="manager"))}
    await eligible(fx, "requester", fx.room_id, away, set())
    files_revoked = await verify_file_controls(fx, controls)

    async with fx.client("manager") as manager:
        await give(manager, "room", str(fx.room_id), "user", str(fx.requester_id), "member")
    new_period = await eligible(fx, "requester", fx.room_id, targets, public)
    assert new_period != original_period
    assert await eligible(fx, "requester", fx.room_id, away, {"public_post"}) == new_period
    await http_views(fx, "requester", first, member=True, decision_visible=False)
    files_rejoined = await verify_file_controls(fx, controls)

    fresh = await material(fx, workers, await fx.approved(agent_ids=[]))
    assert fresh.request != first.request
    assert fresh.run != first.run
    assert (
        await eligible(fx, "requester", fx.room_id, fresh.targets(), public | private) == new_period
    )
    await http_views(fx, "requester", fresh, member=True, decision_visible=True)
    mismatch = {
        "different_assignment": RoomRunDetailAudience(fresh.request, first.assignment, fresh.run),
        "different_physical_run": RoomRunDetailAudience(fresh.request, fresh.assignment, first.run),
        "different_interrupt": RoomWaitAudience(
            fresh.request, fresh.assignment, first.approval, "approval"
        ),
    }
    await eligible(fx, "requester", fx.room_id, mismatch, set())
    async with fx.client("manager") as manager:
        await revoke(manager, fx.agent_grants[fx.agent_a])
    await eligible(fx, "requester", fx.room_id, fresh.targets(), public)
    await http_views(fx, "requester", fresh, member=True, decision_visible=False)

    return {
        "organizations_with_positive_shared_read": 2,
        "actors": [
            "requester",
            "non_requesting_room_and_agent_owner",
            "newly_joined_member",
        ],
        "public_decisions": sorted(public),
        "original_requester_private_decisions": sorted(private),
        "private_grants_to_other_recipients": 0,
        "cross_org_or_mismatched_run_grants": 0,
        "revoked_reader_grants": 0,
        "rejoined_period_distinct": True,
        "retained_posts_visible_after_rejoin": ["before_exit", "posted_during_absence"],
        "closed_period_private_grants_after_rejoin": 0,
        "fresh_period_original_requester_private_decisions": sorted(private),
        "agent_run_revocation_kept_shared_status_and_removed_private_detail": True,
        "ordinary_http": [
            "room_detail",
            "approval_inbox",
            "private_conversation_detail",
        ],
        "personal_agent_list_summaries_and_unread_stable_for_requester_and_owner": True,
        "public_body_transports_exercised": [],
        "personal_file_http": {
            "before": files_before,
            "removed": files_revoked,
            "rejoined": files_rejoined,
        },
    }
