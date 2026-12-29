"""Pre-assignment provider obligations survive retries, missing usage and price changes."""

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import feature_settings as features
from app.exceptions import AppError
from app.models.daily_spend_user import DailySpendUser
from app.models.model import Model
from app.models.organization import OrganizationMember, Tenant
from app.models.room_router_call import RoomRouterCall
from app.models.room_work import RoomRequest
from app.models.token_usage import TokenUsage
from app.services.room_router_usage import reserve_room_router_call, settle_room_router_call
from app.services.room_usage import RoomSpend, room_spend
from app.services.room_work_budget import RoomBudgetExceeded
from app.tenancy.limits import reset_cache
from tests.authz.e01_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import make_direct_work
from tests.rooms.test_room_retry_versions import scene as scene


async def test_preassignment_obligation_can_settle_after_unmeasured_response_once(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db, agent_count=0)
    root = RoomRequest(
        room_id=work.room.id,
        org_id=work.actor.org_id,
        tenant_id=work.actor.tenant_id,
        requester_user_id=work.actor.user_id,
        member_period_id=work.period.id,
        message_id=work.message.id,
    )
    model = Model(
        model_name="router",
        display_name="Router",
        provider="openai",
        cost_per_input_token=Decimal("0.003"),
        cost_per_output_token=Decimal("0.01"),
    )
    db.add_all([root, model])
    await db.flush()
    call = {"room_id": root.room_id, "request_id": root.id, "call_id": uuid4()}
    assert not await reserve_room_router_call(
        db, context=unit_context(OTHER_USER_ID), model=model, credential_scope="tenant", **call
    )
    member = await db.get_one(OrganizationMember, (work.actor.org_id, work.actor.user_id))
    member.weekly_spend_limit = Decimal(0)
    await db.commit()
    reset_cache()
    with pytest.raises(AppError) as denied:
        await reserve_room_router_call(
            db, context=work.actor, model=model, credential_scope="tenant", **call
        )
    assert (denied.value.status, (denied.value.details or {}).get("kind")) == (429, "weekly_spend")
    assert await db.scalar(select(RoomRouterCall.id)) is None
    member.weekly_spend_limit = None
    await db.commit()
    reset_cache()
    assert await reserve_room_router_call(
        db, context=work.actor, model=model, credential_scope="tenant", **call
    )
    await db.commit()
    assert await room_spend(db, room_id=root.room_id) == RoomSpend(Decimal(0), 0, 1, 0)
    assert not await reserve_room_router_call(
        db, context=work.actor, model=model, credential_scope="tenant", **call
    )
    assert await settle_room_router_call(
        db,
        context=work.actor,
        prompt_tokens=None,
        completion_tokens=None,
        **call,
    )
    await db.commit()
    assert await room_spend(db, room_id=root.room_id) == RoomSpend(Decimal(0), 1, 0, 0)
    tenant = await db.get_one(Tenant, work.actor.tenant_id)
    tenant.settings = features.with_feature(
        tenant.settings, features.ROOM_ALLOW_UNMEASURED_COST, False
    )
    model.cost_per_input_token = Decimal("9")
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as blocked:
        await reserve_room_router_call(
            db,
            context=work.actor,
            model=model,
            credential_scope="tenant",
            room_id=root.room_id,
            request_id=root.id,
            call_id=uuid4(),
        )
    assert blocked.value.reason == "unmeasured_spend"
    assert not await settle_room_router_call(
        db,
        context=unit_context(OTHER_USER_ID),
        prompt_tokens=300,
        completion_tokens=10,
        **call,
    )
    assert await settle_room_router_call(
        db,
        context=work.actor,
        prompt_tokens=300,
        completion_tokens=10,
        **call,
    )
    await db.commit()
    assert not await settle_room_router_call(
        db,
        context=work.actor,
        prompt_tokens=300,
        completion_tokens=10,
        **call,
    )
    assert await room_spend(db, room_id=root.room_id) == RoomSpend(Decimal("1"), 0, 0, 310)
    row = await db.get_one(TokenUsage, call["call_id"])
    assert row.caller_user_id == work.actor.user_id
    assert row.room_request_id == root.id and row.room_assignment_id is None
    assert (row.run_id, row.auxiliary_run_id, row.conversation_id, row.agent_id) == (None,) * 4
    assert await db.scalar(select(func.count()).select_from(RoomRouterCall)) == 1
    spend = (await db.scalars(select(DailySpendUser))).one()
    assert spend.total_cost_usd == row.estimated_cost and spend.request_count == 1


@pytest.mark.parametrize("priced", [True, False])
async def test_gateway_posting_counts_toward_room_budget_for_requester_only(
    db, monkeypatch, priced
):
    from app.models.execution_contract import Attempt, Reservation
    from app.models.spend_event import SpendEvent
    from app.schemas.room_authors import RoomRosterEntry
    from app.services.room_routing_model import RouterBilling, ask_router
    from app.services.system_credential_resolver import ResolvedSystemModel
    from tests.conftest import TestSession
    from tests.llm_gateway.fakes import MODELS, URLS, Provider

    monkeypatch.setattr("app.database.async_session", TestSession)
    wire = Provider(
        '{"kind":"no_action","candidate_id":null,"task_id":null,"confidence":"high"}'
    ).install(monkeypatch)
    work = await make_direct_work(db, agent_count=0)
    root = RoomRequest(
        room_id=work.room.id,
        org_id=work.actor.org_id,
        tenant_id=work.actor.tenant_id,
        requester_user_id=work.actor.user_id,
        member_period_id=work.period.id,
        message_id=work.message.id,
    )
    model = Model(
        model_name=MODELS["openai"],
        display_name="Router",
        provider="openai",
        base_url=URLS["openai"],
        cost_per_input_token=Decimal("0.003") if priced else None,
        cost_per_output_token=Decimal("0.01") if priced else None,
    )
    db.add_all([root, model])
    await db.flush()
    call_id = uuid4()
    call = {"room_id": root.room_id, "request_id": root.id, "call_id": call_id}
    assert await reserve_room_router_call(
        db, context=work.actor, model=model, credential_scope=None, **call
    )
    await db.commit()
    candidates = [
        RoomRosterEntry(
            kind="agent", id=uuid4(), display_name=name, can_request=True, can_mention=True
        )
        for name in ("리서치", "검토")
    ]
    result = await ask_router(
        ResolvedSystemModel("openai", model.model_name, "fixture", model.base_url),
        "안녕하세요",
        candidates,
        {},
        billing=RouterBilling(work.actor, model, call_id),
    )
    assert result.kind == "no_action"
    assert await settle_room_router_call(
        db,
        context=work.actor,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        **call,
    )
    await db.commit()
    assert len(wire.sent) == 1
    assert (await db.scalars(select(Attempt))).one().request_id == call_id
    assert (await db.scalars(select(Reservation))).one().state == "settled"
    [event] = (await db.scalars(select(SpendEvent))).all()
    assert event.purpose == "room_router" and event.user_id == work.actor.user_id
    assert (await db.scalars(select(DailySpendUser))).one().request_count == 1
    assert await db.scalar(select(TokenUsage.id)) is None
    expected = RoomSpend(Decimal("0.07") if priced else Decimal(0), int(not priced), 0, 14)
    assert await room_spend(db, room_id=root.room_id) == expected
    assert (
        await room_spend(db, room_id=root.room_id, request_id=root.id, viewer=work.actor)
        == expected
    )
    hidden = RoomSpend(Decimal(0), 0, 0, 0)
    assert await room_spend(db, room_id=root.room_id, request_id=uuid4()) == hidden
    assert await room_spend(db, room_id=root.room_id, viewer=unit_context(OTHER_USER_ID)) == hidden


async def test_room_router_keeps_one_charge_per_post_under_the_retired_caller_setting(
    scene, client, monkeypatch
):
    from unittest.mock import AsyncMock
    from uuid import UUID

    import httpx2

    from app.config import settings
    from app.models.execution_contract import Attempt, Reservation
    from app.models.room import Room
    from app.services import room_request_routing
    from app.services.system_credential_resolver import ResolvedSystemModel
    from tests.authz.lease_provider_wire import one_wire_for_both_paths
    from tests.conftest import TestSession
    from tests.llm_gateway.fakes import ANSWERS, MODELS, URLS
    from tests.rooms.test_room_manual_opinions import _request

    async with TestSession() as db:
        room = await db.get_one(Room, scene.room.id)
        room.response_mode = "suggest"
        model = Model(
            model_name=MODELS["openai"],
            display_name="Router",
            provider="openai",
            base_url=URLS["openai"],
            cost_per_input_token=Decimal("0.003"),
            cost_per_output_token=Decimal("0.01"),
        )
        db.add(model)
        await db.commit()
    resolved = ResolvedSystemModel("openai", model.model_name, "fixture", model.base_url)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(room_request_routing, "async_session", TestSession)
    monkeypatch.setattr(
        room_request_routing, "resolve_system_model", AsyncMock(return_value=resolved)
    )

    def reply(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "openai.example.test"
        body = '{"kind":"no_action","candidate_id":null,"task_id":null,"confidence":"high"}'
        return httpx2.Response(200, json=ANSWERS["openai"](body))

    async def post():
        result, _ = await _request(client, scene)
        async with TestSession() as db:
            root = await db.get_one(RoomRequest, UUID(str(result["requestId"])))
            assert root.routing_verdict and root.routing_verdict["kind"] == "no_action"
            assert root.routing_verdict["model"] == resolved.model_name
            assert await room_spend(
                db, room_id=scene.room.id, request_id=root.id, viewer=scene.actor
            ) == RoomSpend(Decimal("0.07"), 0, 0, 14)
            return root.id

    with one_wire_for_both_paths(monkeypatch, reply):
        with monkeypatch.context() as disabled:
            disabled.setenv("LLM_GATEWAY_CALLERS", "followup")
            assert not hasattr(settings, "llm_gateway_callers")
            first = await post()
            async with TestSession() as db:
                assert await db.scalar(select(Attempt.purpose)) == "room_router"
                assert await db.scalar(select(TokenUsage)) is None
        second = await post()
    assert first != second
    async with TestSession() as db:
        attempts = (await db.scalars(select(Attempt))).all()
        holds = (await db.scalars(select(Reservation))).all()
        [daily] = (await db.scalars(select(DailySpendUser))).all()
        assert [a.purpose for a in attempts] == ["room_router"] * 2
        assert {r.effect_id for r in holds} == {a.effect_id for a in attempts}
        assert [r.state for r in holds] == ["settled"] * 2
        assert (daily.request_count, daily.total_cost_usd) == (2, Decimal("0.14"))
        assert await room_spend(db, room_id=scene.room.id) == RoomSpend(Decimal("0.14"), 0, 0, 28)
