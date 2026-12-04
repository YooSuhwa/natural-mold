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
        db, context=work.actor, prompt_tokens=None, completion_tokens=None, **call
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
        db, context=unit_context(OTHER_USER_ID), prompt_tokens=300, completion_tokens=10, **call
    )
    assert await settle_room_router_call(
        db, context=work.actor, prompt_tokens=300, completion_tokens=10, **call
    )
    await db.commit()
    assert not await settle_room_router_call(
        db, context=work.actor, prompt_tokens=300, completion_tokens=10, **call
    )
    assert await room_spend(db, room_id=root.room_id) == RoomSpend(Decimal("1"), 0, 0, 310)
    row = await db.get_one(TokenUsage, call["call_id"])
    assert row.caller_user_id == work.actor.user_id
    assert row.room_request_id == root.id and row.room_assignment_id is None
    assert (row.run_id, row.auxiliary_run_id, row.conversation_id, row.agent_id) == (None,) * 4
    assert await db.scalar(select(func.count()).select_from(RoomRouterCall)) == 1
    spend = (await db.scalars(select(DailySpendUser))).one()
    assert spend.total_cost_usd == row.estimated_cost and spend.request_count == 1
