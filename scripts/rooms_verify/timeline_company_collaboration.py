"""Exercise the evaluated company router with two independent opinions and one synthesis."""

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from collaboration_evaluation import evaluate
from room_http import checked
from sqlalchemy import func, select
from timeline_client import command, command_input
from timeline_route_model import configure_router
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomRequest, RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_routing_model import routing_profile
from app.services.system_credential_resolver import ResolvedSystemModel


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    model = ResolvedSystemModel(
        "openai_compatible",
        os.environ["ROOMS_EVAL_MODEL"],
        os.environ["ROOMS_EVAL_PROXY_TOKEN"],
        os.environ["ROOMS_EVAL_PROXY_URL"],
    )
    report = await evaluate(model)
    (folder / "model.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    assert report["correct"] == report["total"]
    assert model.api_key and model.base_url
    await configure_router(fx, model.base_url, model.model_name, api_key=model.api_key)
    stack.worker.env["ROOMS_EVALUATED_ROUTING_PROFILES"] = json.dumps(
        {str(fx.tenant_id): routing_profile(model, collaboration=True)}
    )
    await stack.restart_replica(1)
    await stack.restart_replica(0)
    other = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("manager") as user, other.client("manager") as replay:
        room = (
            await checked(
                user, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())}
            )
        ).json()["id"]
        await checked(
            user,
            "PATCH",
            f"/api/rooms/{room}",
            200,
            json={"response_mode": "automatic"},
        )
        for agent, role in [
            (fx.agent_a, "researcher"),
            (fx.agent_b, "reviewer"),
            (fx.agent_c, "writer"),
        ]:
            await checked(
                user,
                "POST",
                f"/api/rooms/{room}/agents",
                201,
                json={"agent_id": str(agent), "role": role},
            )
        runs = {}
        for case, product, text, agents in [
            (
                "opinions",
                "opinions",
                "조사 담당자와 검토 담당자에게 각자 의견을 하나씩 받아 줘.",
                [fx.agent_a, fx.agent_b],
            ),
            (
                "synthesis",
                "synthesis",
                "조사 담당자가 근거를 조사하고 작성 담당자가 그 공개 결과를 취합해 최종본 하나를 작성해 줘.",
                [fx.agent_a, fx.agent_c],
            ),
            (
                "sequential_review",
                "synthesis",
                "조사 담당자가 근거를 조사하고 작성 담당자가 그 결과로 초안을 쓴 뒤 검토 담당자가 검토한 최종본 하나만 줘.",
                [fx.agent_a, fx.agent_c, fx.agent_b],
            ),
        ]:
            body = command_input(
                room, "room_post", uuid4(), text=text, requestAgent=True
            )
            receipt, _ = await command(user, room, body)
            assert (await command(replay, room, body))[0] == receipt
            root_id = UUID(receipt["requestId"])
            async with asyncio.timeout(130):
                while True:
                    async with fx.db("manager") as db:
                        root = await db.get_one(RoomRequest, root_id)
                        verdict = root.routing_verdict or {}
                        attempts = list(
                            (
                                await db.scalars(
                                    select(RoomAssignment).where(
                                        RoomAssignment.request_id == root_id
                                    )
                                )
                            ).all()
                        )
                        assert verdict.get("plan", {}).get("product") == product, (
                            product,
                            verdict.get("kind"),
                            root.plan_state,
                        )
                        assert (
                            root.plan_state == "running"
                            or root.plan_state == "completed"
                        ), (
                            product,
                            root.plan_state,
                            [(a.status, a.outcome) for a in attempts],
                        )
                        if root.plan_state == "completed":
                            assert (
                                len(attempts) == len(agents)
                                and {a.agent_id for a in attempts} == set(agents)
                                and all(a.status == "completed" for a in attempts)
                            )
                            assert sum(a.is_current for a in attempts) == (
                                2 if product == "opinions" else 1
                            )
                            runs[case] = await db.scalar(
                                select(func.count())
                                .select_from(RoomAssignmentRun)
                                .where(RoomAssignmentRun.request_id == root_id)
                            )
                            assert runs[case] == len(agents)
                            if product == "synthesis":
                                assert [
                                    row.agent_id
                                    for row in sorted(
                                        attempts, key=lambda a: a.attempt_no
                                    )
                                ] == agents
                            calls = (
                                await db.scalars(
                                    select(RoomRouterCall).where(
                                        RoomRouterCall.request_id == root_id
                                    )
                                )
                            ).all()
                            assert len(calls) == 1 and calls[0].status == "settled"
                            break
                    await asyncio.sleep(0.5)
    return {
        "model": model.model_name,
        "cases": report["correct"],
        "physical_runs": runs,
        "router_calls_per_post": 1,
    }
