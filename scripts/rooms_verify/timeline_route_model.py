"""Call the configured text_primary through a loopback provider and verify one charged decision."""

# ruff: noqa: S101 -- assertions are acceptance criteria.
import asyncio
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from aiohttp import web
from app.authz.platform_scope import PlatformScope
from app.credentials.creation import CredentialCreation
from app.credentials.service import create
from app.models.model import Model
from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.system_llm_setting import SystemLlmSetting
from app.models.token_usage import TokenUsage
from app.services.room_routing_model import routing_profile
from app.services.system_credential_resolver import ResolvedSystemModel
from room_http import checked, give
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from timeline_client import command, command_input, post
from timeline_stack import TimelineStack
from work_fixture_seed import _isolated_admin
from work_fixtures import WorkFixture


async def configure_router(
    fx: WorkFixture, origin: str, model_name: str, *, api_key: str = "isolated-room-fixture"
) -> None:
    engine = create_async_engine(_isolated_admin(fx.api_base))
    try:
        async with async_sessionmaker(engine).begin() as db:
            cred = await create(
                db,
                CredentialCreation(
                    definition_key="openai_compatible",
                    name="Room routing fixture",
                    data={"api_key": api_key, "base_url": origin},
                ),
                PlatformScope(),
            )
            slot = await db.scalar(
                select(SystemLlmSetting).where(
                    SystemLlmSetting.role == "text_primary", SystemLlmSetting.tenant_id.is_(None)
                )
            )
            if slot is None:
                slot = SystemLlmSetting(role="text_primary")
                db.add(slot)
            slot.model_name, slot.credential_id = model_name, cred.id
            db.add(
                Model(
                    provider="openai_compatible",
                    model_name=model_name,
                    display_name=model_name,
                    cost_per_input_token=Decimal("0.00001"),
                    cost_per_output_token=Decimal("0.00002"),
                )
            )
    finally:
        await engine.dispose()


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    calls = []
    target = str(fx.agent_a)
    model_name = "rooms-routing-fixture"

    async def provider(request: web.Request) -> web.Response:
        body = await request.json()
        assert "tools" not in body
        data = json.loads(body["messages"][-1]["content"])
        assert target in {row["id"] for row in data["candidates"]}
        calls.append(body["model"])
        verdict = {"kind": "suggest", "candidate_id": target, "task_id": None, "confidence": "high"}
        if data["request"] == "검증된 분석 담당자에게 맡길 작업":
            verdict["kind"] = "assign"
        raw = json.dumps(verdict)
        if data["request"] == "앞선 작업의 같은 표를 수정해 주세요":
            prior = next(row for row in data["existing_tasks"] if row["agent_id"] == target)
            raw = json.dumps({**verdict, "kind": "existing_task", "task_id": prior["id"]})
        elif data["request"] == "확인했습니다. 고맙습니다":
            raw = json.dumps({**verdict, "kind": "no_action", "candidate_id": None})
        elif data["request"] == "두 분야에 걸친 요청":
            raw = json.dumps({**verdict, "confidence": "low"})
        elif data["request"] == "권한 밖 후보를 선택한 응답":
            raw = json.dumps({**verdict, "candidate_id": str(uuid4())})
        elif data["request"] == "형식이 깨진 응답":
            raw = "{"
        elif data["request"] == "지연된 응답":
            await asyncio.sleep(6)
        return web.json_response(
            {
                "id": "route-fixture",
                "object": "chat.completion",
                "created": 1,
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": raw},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 19, "completion_tokens": 9, "total_tokens": 28},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", provider)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        origin = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
        await configure_router(fx, origin, model_name)
        room = fx.room_id
        peer = replace(fx, api_base=stack.api_bases[1])
        async with (
            fx.client("manager") as manager,
            fx.client("requester") as user,
            peer.client("requester") as other,
        ):
            await checked(
                manager, "PATCH", f"/api/rooms/{room}", 200, json={"response_mode": "suggest"}
            )
            data = command_input(
                room,
                "room_post",
                uuid4(),
                text="지난달 환불 사유를 정리해 주세요",
                requestAgent=True,
            )
            accepted, _ = await command(user, room, data)
            replay, _ = await command(other, room, data)
            assert accepted == replay
            assert calls == [model_name]
            root = UUID(accepted["requestId"])
            async with fx.db() as db:
                request = await db.get(RoomRequest, root)
                assert request is not None
                assert request.routing_verdict
                verdict = request.routing_verdict
                assert verdict["candidate"] == target
                assert verdict["kind"] == "suggest"
                charge = (
                    await db.scalars(
                        select(RoomRouterCall).where(RoomRouterCall.request_id == root)
                    )
                ).one()
                assert charge.status == "settled"
                usage = await db.get(TokenUsage, charge.id)
                assert usage is not None
                assert usage.total_tokens == 28
                assert not await db.scalar(
                    select(RoomAssignment.id).where(RoomAssignment.request_id == root)
                )
            result = await checked(
                other, "GET", f"/api/rooms/{room}/work-items", 200, params={"group": "unassigned"}
            )
            assert result.json()["items"][0]["routing_choices"]["recommended_id"] == target
            confirm = command_input(
                room,
                "room_assign",
                uuid4(),
                taskId=accepted["taskId"],
                expectedAssignmentId=None,
                agentId=target,
            )
            await command(user, room, confirm)
            await post(user, room, "다음 주 회의 공지입니다")
            assert calls == [model_name]
            outcomes = {}
            for text, expected in [
                ("앞선 작업의 같은 표를 수정해 주세요", "existing_task"),
                ("확인했습니다. 고맙습니다", "no_action"),
                ("두 분야에 걸친 요청", "clarify"),
                ("권한 밖 후보를 선택한 응답", "clarify"),
                ("형식이 깨진 응답", "clarify"),
                ("지연된 응답", "clarify"),
            ]:
                row, _ = await command(
                    user,
                    room,
                    command_input(
                        room,
                        "room_post",
                        uuid4(),
                        text=text,
                        requestAgent=True,
                    ),
                )
                async with fx.db() as db:
                    saved = await db.get(RoomRequest, UUID(row["requestId"]))
                    assert saved is not None and saved.routing_verdict
                    kind = saved.routing_verdict["kind"]
                    assert kind == expected
                    assert not await db.scalar(
                        select(RoomAssignment.id).where(RoomAssignment.request_id == saved.id)
                    )
                    outcomes[text] = {
                        "kind": kind,
                        "elapsed_ms": saved.routing_verdict["elapsed_ms"],
                    }
                if kind in ("existing_task", "no_action"):
                    page = await checked(
                        other,
                        "GET",
                        f"/api/rooms/{room}/work-items",
                        200,
                        params={"group": "unassigned"},
                    )
                    choices = next(
                        item["routing_choices"]
                        for item in page.json()["items"]
                        if item["task_id"] == row["taskId"]
                    )
                    if kind == "no_action":
                        assert choices["no_action_suggested"] and not choices["existing_thread"]
                        continue
                    assert choices["existing_task_id"] == accepted["taskId"]
                    assert choices["existing_thread"]["message_id"] == accepted["messageId"]
            assert calls == [model_name] * 7
            solo = (
                await checked(manager, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())})
            ).json()["id"]
            await checked(
                manager, "PATCH", f"/api/rooms/{solo}", 200, json={"response_mode": "automatic"}
            )
            for agent in (fx.agent_a, fx.agent_b):
                await checked(
                    manager,
                    "POST",
                    f"/api/rooms/{solo}/agents",
                    201,
                    json={"agent_id": str(agent), "role": "member"},
                )

            def select_request() -> dict:
                return command_input(
                    solo,
                    "room_post",
                    uuid4(),
                    text="검증된 분석 담당자에게 맡길 작업",
                    requestAgent=True,
                )

            no_profile, _ = await command(manager, solo, select_request())
            evaluated = routing_profile(
                ResolvedSystemModel("openai_compatible", model_name, None, origin)
            )
            stack.worker.env["ROOMS_EVALUATED_ROUTING_PROFILES"] = json.dumps(
                {str(fx.tenant_id): evaluated}
            )
            await stack.restart_replica(1)
            async with peer.client("manager") as eligible:
                payload = select_request()
                applied, _ = await command(eligible, solo, payload)
                replayed, _ = await command(manager, solo, payload)
                assert applied == replayed
                await give(manager, "room", solo, "user", str(fx.requester_id), "member")
                multiplayer, _ = await command(eligible, solo, select_request())
            async with fx.db() as db:
                for receipt in (no_profile, multiplayer):
                    assert not await db.scalar(
                        select(RoomAssignment.id).where(
                            RoomAssignment.request_id == UUID(receipt["requestId"])
                        )
                    )
                assigned = (
                    await db.scalars(
                        select(RoomAssignment).where(
                            RoomAssignment.request_id == UUID(applied["requestId"])
                        )
                    )
                ).one()
                assert assigned.agent_id == fx.agent_a
                chosen = await db.get(RoomRequest, UUID(applied["requestId"]))
                assert chosen and chosen.routing_verdict
                assert chosen.routing_verdict["assignment"] == str(assigned.id)
            assert calls == [model_name] * 10
            return {
                "profiled_single_person_assignments": 1,
                "unprofiled_assignments": 0,
                "profiled_multi_person_assignments": 0,
                "physical_provider_calls": len(calls),
                "fixed_responses": outcomes,
                "ordinary_post_router_calls": 0,
                "first_request_provider_calls": 1,
                "replayed_receipt": True,
                "observed_tokens": 28,
                "suggestion_mode_automatic_assignments": 0,
                "elapsed_ms": verdict["elapsed_ms"],
            }
    finally:
        await runner.cleanup()
