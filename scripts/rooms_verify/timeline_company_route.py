"""Evaluate the selected model through the live proxy and apply it to one synthetic Room request."""

# ruff: noqa: S101 -- each assertion verifies a release condition.
import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.token_usage import TokenUsage
from app.services.room_routing_model import routing_profile
from app.services.system_credential_resolver import ResolvedSystemModel
from room_http import checked
from routing_evaluation import evaluate
from sqlalchemy import func, select
from timeline_client import command, command_input
from timeline_route_model import configure_router
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    model = ResolvedSystemModel(
        "openai_compatible",
        os.environ["ROOMS_EVAL_MODEL"],
        os.environ["ROOMS_EVAL_PROXY_TOKEN"],
        os.environ["ROOMS_EVAL_PROXY_URL"],
    )
    score = await evaluate(model)
    (folder / "live-routing.json").write_text(
        json.dumps(score, indent=2, ensure_ascii=False) + "\n"
    )
    assert score["correct"] == score["total"]
    assert model.base_url and model.api_key
    await configure_router(fx, model.base_url, model.model_name, api_key=model.api_key)
    stack.worker.env["ROOMS_EVALUATED_ROUTING_PROFILES"] = json.dumps(
        {str(fx.tenant_id): routing_profile(model)}
    )
    await stack.restart_replica(1)
    other = replace(fx, api_base=stack.api_bases[1])
    async with other.client("manager") as user, fx.client("manager") as replay:
        room = (
            await checked(user, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())})
        ).json()["id"]
        await checked(user, "PATCH", f"/api/rooms/{room}", 200, json={"response_mode": "automatic"})
        for agent, role in [(fx.agent_a, "researcher"), (fx.agent_b, "writer")]:
            await checked(
                user,
                "POST",
                f"/api/rooms/{room}/agents",
                201,
                json={"agent_id": str(agent), "role": role},
            )
        payload = command_input(
            room,
            "room_post",
            uuid4(),
            text="지난달 환불 요청 사유를 건수별로 분석해 줘.",
            requestAgent=True,
        )
        accepted, _ = await command(user, room, payload)
        duplicate, _ = await command(replay, room, payload)
        assert duplicate == accepted
        request_id = UUID(accepted["requestId"])
        async with asyncio.timeout(60):
            while True:
                async with fx.db() as db:
                    root = await db.get(RoomRequest, request_id)
                    assert root and root.routing_verdict
                    verdict = root.routing_verdict
                    if verdict["kind"] != "assign" or not verdict.get("assignment"):
                        raise AssertionError(
                            f"Live assignment missing: kind={verdict['kind']}, reason={verdict['reason']}, "
                            f"model={verdict.get('model')}, expected_candidate={verdict.get('candidate') == str(fx.agent_a)}, "
                            f"matching_profile={verdict.get('profile') == routing_profile(model)}"
                        )
                    attempt = (
                        await db.scalars(
                            select(RoomAssignment).where(RoomAssignment.request_id == request_id)
                        )
                    ).one()
                    assert attempt.agent_id == fx.agent_a
                    if attempt.status == "completed":
                        break
                    assert attempt.status in ("queued", "running")
                await asyncio.sleep(0.25)
        async with fx.db() as db:
            call = (
                await db.scalars(
                    select(RoomRouterCall).where(RoomRouterCall.request_id == request_id)
                )
            ).one()
            usage = await db.get(TokenUsage, call.id)
            assert call.status == "settled" and usage and usage.total_tokens > 0
            runs = await db.scalar(
                select(func.count())
                .select_from(RoomAssignmentRun)
                .where(RoomAssignmentRun.assignment_id == attempt.id)
            )
            assert runs == 1
        return {
            "configured_model": model.model_name,
            "fixed_cases": score["correct"],
            "evaluation_p95_ms": score["p95_ms"],
            "model_calls_for_post": 1,
            "charged_router_tokens": usage.total_tokens,
            "physical_worker_runs": runs,
            "replica_receipt_replayed": True,
        }
