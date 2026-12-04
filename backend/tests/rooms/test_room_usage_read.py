"""Room readers see their own bills, including work that precedes an assignment."""

from decimal import Decimal
from uuid import uuid4

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.feature_settings import PROJECTS_ROOMS, ROOM_ALLOW_UNMEASURED_COST, with_feature
from app.models.authz import ResourceGrant
from app.models.model import Model
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from app.models.room_work import RoomMessage, RoomRequest
from app.services.room_router_usage import reserve_room_router_call, settle_room_router_call
from tests.authz.d04_support import AuthzSwitch, authz
from tests.authz.e01_support import OTHER_USER_ID, THIRD_USER_ID, add_member, make_admin, seed
from tests.authz.h01_support import acting_as
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.member_period_fixture import seed_confirmed_membership

__all__ = ["authz"]


async def _router_call(
    db: AsyncSession, period: RoomMemberPeriod, model: Model, *, tokens: int | None = None
) -> None:
    scope = {"room_id": period.room_id, "org_id": period.org_id, "tenant_id": period.tenant_id}
    message = RoomMessage(
        **scope,
        thread_id=uuid4(),
        member_period_id=period.id,
        author_user_id=period.user_id,
        body="private-usage-test-message",
        client_request_id=str(uuid4()),
    )
    db.add(message)
    await db.flush()
    request = RoomRequest(
        **scope, message_id=message.id, requester_user_id=period.user_id, member_period_id=period.id
    )
    db.add(request)
    await db.flush()
    call_id = uuid4()
    context = unit_context(period.user_id)
    assert await reserve_room_router_call(
        db,
        context=context,
        room_id=period.room_id,
        request_id=request.id,
        call_id=call_id,
        model=model,
        credential_scope="tenant",
    )
    await db.commit()
    if tokens is None:
        return
    assert await settle_room_router_call(
        db,
        context=context,
        room_id=period.room_id,
        request_id=request.id,
        call_id=call_id,
        prompt_tokens=tokens,
        completion_tokens=0,
    )
    await db.commit()


async def test_each_room_viewer_gets_only_their_own_postings(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, authz: AuthzSwitch
) -> None:
    await seed(db)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = with_feature(
        with_feature(tenant.settings, PROJECTS_ROOMS, True), ROOM_ALLOW_UNMEASURED_COST, True
    )
    room = Room(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=TEST_USER_ID)
    sibling = Room(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=TEST_USER_ID)
    model = Model(
        provider="openai",
        model_name="router-test",
        display_name="Router",
        cost_per_input_token=Decimal("0.01"),
        cost_per_output_token=Decimal("0.02"),
    )
    db.add_all([room, sibling, model])
    await db.flush()
    db.add(
        ResourceGrant(
            org_id=room.org_id,
            tenant_id=room.tenant_id,
            resource_type="room",
            resource_id=room.id,
            relation="manager",
            principal_type="user",
            principal_id=OTHER_USER_ID,
        )
    )
    owner, other_room = await seed_confirmed_membership(db, TEST_USER_ID, room, sibling)
    (manager,) = await seed_confirmed_membership(db, OTHER_USER_ID, room)
    authz.use(
        frozenset(
            (f"user:{uid}", "can_view", f"room:{room.id}") for uid in (TEST_USER_ID, OTHER_USER_ID)
        )
    )
    await _router_call(db, owner, model, tokens=3)
    await _router_call(db, other_room, model, tokens=70)
    await _router_call(db, manager, model, tokens=40)
    await _router_call(db, manager, model)
    for user_id, tokens, all_tokens, pending in (
        (TEST_USER_ID, 3, 73, 0),
        (OTHER_USER_ID, 40, 40, 1),
    ):
        with acting_as(test_app, user_id):
            response = await client.get(f"/api/rooms/{room.id}/usage")
            summary = await client.get("/api/usage/summary")
            daily = await client.get("/api/usage/daily", params={"target_kind": "user"})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        result = response.json()
        assert Decimal(result.pop("priced_usd")) == Decimal(tokens) / 100
        assert result == {"unpriced_count": 0, "pending_count": pending, "total_tokens": tokens}
        assert summary.status_code == daily.status_code == 200
        assert summary.json() == {
            "period": "all",
            "prompt_tokens": all_tokens,
            "completion_tokens": 0,
            "total_tokens": all_tokens,
            "estimated_cost_usd": all_tokens / 100,
            "by_agent": [],
        }
        [day] = daily.json()
        assert day["total_tokens_in"] == all_tokens and day["total_cost_usd"] == all_tokens / 100
        assert day["target_id"] is None and day["target_label"] is None

    await add_member(db, THIRD_USER_ID)
    await make_admin(db, THIRD_USER_ID)
    authz.use(frozenset({(f"user:{THIRD_USER_ID}", "can_govern", f"room:{room.id}")}))
    with acting_as(test_app, THIRD_USER_ID):
        hidden = await client.get(f"/api/rooms/{room.id}/usage")
        missing = await client.get(f"/api/rooms/{uuid4()}/usage")
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["error"]["code"] == missing.json()["error"]["code"] == "ROOM_NOT_FOUND"
