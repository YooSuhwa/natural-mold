"""Verify automatic Room assignment through real commands, roster changes, and worker delivery."""

# ruff: noqa: S101 -- these receipts are acceptance criteria.
import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.schemas.conversation_gate import ConversationGateConfig
from room_http import checked, give
from sqlalchemy import func, select
from timeline_client import command, command_input, post
from timeline_policy_config import company_policies
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    alternate = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("manager") as owner, alternate.client("manager") as peer:
        created = await checked(owner, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())})
        room = created.json()["id"]
        await checked(
            owner, "PATCH", f"/api/rooms/{room}", 200, json={"response_mode": "automatic"}
        )

        def request(text: str) -> dict:
            return command_input(room, "room_post", uuid4(), text=text, requestAgent=True)

        empty, _ = await command(owner, room, request("담당자가 없는 요청"))
        await checked(
            owner,
            "POST",
            f"/api/rooms/{room}/agents",
            201,
            json={"agent_id": str(fx.agent_a), "role": "reviewer"},
        )
        ordinary = await post(owner, room, "이번 주 회의 공지")
        assert "requestId" not in ordinary
        payload = request("이 자료를 검토해 주세요")
        (single, _), (repeat, _) = await asyncio.gather(
            command(owner, room, payload), command(peer, room, payload)
        )
        assert repeat == single
        async with asyncio.timeout(60):
            while True:
                async with fx.db() as db:
                    attempt = await db.scalar(
                        select(RoomAssignment).where(
                            RoomAssignment.request_id == UUID(single["requestId"])
                        )
                    )
                    if attempt is not None and attempt.status == "completed":
                        assert attempt.agent_id == fx.agent_a
                        break
                    assert attempt is None or attempt.status in ("queued", "running")
                await asyncio.sleep(0.25)

        async with company_policies(fx) as policies:
            await policies.save(
                ConversationGateConfig(
                    web_mode="enforce",
                    required_detector="common",
                    prohibit_original=True,
                    on_detection="redact",
                )
            )
            protected, _ = await command(peer, room, request("보호 설정이 켜진 요청"))
        await give(owner, "room", room, "user", str(fx.requester_id), "member")
        multi, _ = await command(peer, room, request("두 사람이 있는 룸의 요청"))
        async with fx.db() as db:
            for receipt in [empty, protected, multi]:
                root = await db.get(RoomRequest, UUID(receipt["requestId"]))
                assert root and root.routing_verdict
                assert root.routing_verdict["kind"] == (
                    "clarify" if receipt == empty else "suggest"
                )
                assert not await db.scalar(
                    select(RoomAssignment.id).where(RoomAssignment.request_id == root.id)
                )
            count = await db.scalar(
                select(func.count())
                .select_from(RoomAssignmentRun)
                .where(RoomAssignmentRun.assignment_id == attempt.id)
            )
            assert count == 1
            assert not await db.scalar(
                select(RoomRouterCall.id).where(RoomRouterCall.room_id == UUID(room))
            )
        return {
            "provider_calls": 0,
            "single_user_runs": count,
            "empty_candidate_runs": 0,
            "protected_runs": 0,
            "multi_user_runs": 0,
            "ordinary_post_requests": 0,
            "replica_replay": True,
        }
