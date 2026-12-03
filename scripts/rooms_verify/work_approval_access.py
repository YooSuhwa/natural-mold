"""Real membership-period replacement and the ordinary organization switch at approval."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import UUID

from room_fixtures import set_room_feature
from room_http import checked, give, revoke
from work_approval import (
    APPROVE,
    PHYSICAL,
    _admit,
    _observe,
    _path,
    _resumed,
    _rows,
    _unschedulable,
    _visible,
    _wait,
)

from app.authz.client import CheckQuery, open_client
from app.config import settings

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


async def permission(fx: WorkFixture, relation: str, obj: str, expected: bool) -> None:
    query = CheckQuery(user=f"user:{fx.requester_id}", relation=relation, object=obj)
    deadline = monotonic() + 15
    async with open_client(settings) as fga:
        while await fga.check(query, consistency="HIGHER_CONSISTENCY") != expected:
            if monotonic() >= deadline:
                raise AssertionError(f"The S15 {relation} grant did not propagate")
            await asyncio.sleep(0.2)


async def verify_held(fx: WorkFixture, workers: Any, message: UUID) -> None:
    current = await _wait(fx, message, fx.agent_a)
    async with fx.client("manager") as manager, fx.client("requester") as requester:
        await set_room_feature(manager, {"org_id": str(fx.org_id)}, False)
        try:
            await checked(requester, "POST", _path(current), 200, json=APPROVE)
            await workers.restart()
            wait_state = """
                SELECT a.status, a.wait_reason, a.hold_reason, p.decision_no,
                       p.room_resume_encrypted IS NOT NULL AS sealed, p.resumed_run_id
                FROM room_assignments a JOIN approval_requests p ON p.room_assignment_id = a.id
                JOIN room_requests q ON q.id = a.request_id
                WHERE q.message_id = :message AND q.room_id = :room
            """
            (held,) = await _observe(
                fx,
                wait_state,
                message,
                "accepted decision held during organization shutdown",
                lambda rows: (
                    len(rows) == 1 and rows[0]["status"] == "waiting" and rows[0]["sealed"]
                ),
            )
            assert held["decision_no"] == 1 and held["resumed_run_id"] is None
            assert (held["wait_reason"], held["hold_reason"]) == ("held", "approval")
            (run,) = await _rows(fx, PHYSICAL, message)
            assert run["status"] == "interrupted"
        finally:
            await set_room_feature(manager, {"org_id": str(fx.org_id)}, True)
    await _resumed(fx, message, current, "approved")


async def verify_period(fixture: WorkFixture) -> None:
    fx = await fixture.sibling_room()
    message = await _admit(fx, fx.agent_a)
    current = await _wait(fx, message, fx.agent_a)
    period_sql = """
        SELECT p.id, p.ended_at, p.id = q.member_period_id AS request_period
        FROM room_requests q JOIN room_member_periods p
          ON p.room_id = q.room_id AND p.user_id = q.requester_user_id
        WHERE q.message_id = :message AND q.room_id = :room
        ORDER BY p.joined_at, p.id
    """
    (original,) = await _rows(fx, period_sql, message)
    assert original["request_period"] and original["ended_at"] is None
    async with fx.client("manager") as manager, fx.client("requester") as requester:
        path = f"/api/resources/room/{fx.room_id}/grants"
        grants = (await checked(manager, "GET", path, 200)).json()["items"]
        (grant_id,) = [
            g["grant_id"]
            for g in grants
            if g["principal"] == {"type": "user", "id": str(fx.requester_id)}
        ]
        assert str(current["approval"]) in await _visible(requester)
        await revoke(manager, grant_id)
        await permission(fx, "can_view", f"room:{fx.room_id}", False)
        await checked(requester, "GET", f"/api/rooms/{fx.room_id}", 404)
        assert str(current["approval"]) not in await _visible(requester)
        await checked(requester, "POST", _path(current), 404, json=APPROVE)
        await give(manager, "room", str(fx.room_id), "user", str(fx.requester_id), "member")
        await permission(fx, "can_view", f"room:{fx.room_id}", True)
        await checked(requester, "GET", f"/api/rooms/{fx.room_id}", 200)
        old, new = await _rows(fx, period_sql, message)
        assert old["id"] == original["id"] and old["request_period"] and old["ended_at"]
        assert new["id"] != old["id"] and not new["request_period"] and new["ended_at"] is None
        assert str(current["approval"]) not in await _visible(requester)
        await checked(requester, "POST", _path(current), 404, json=APPROVE)
    await _unschedulable(fx, current, message, revoked=True)
