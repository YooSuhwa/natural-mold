"""Account erasure deletes the physical bills but preserves spend in the surviving room."""

from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.conversation import Conversation
from app.models.daily_spend_model import DailySpendModel
from app.models.daily_spend_user import DailySpendUser
from app.models.image_description_charge import ImageDescriptionCharge
from app.models.model import Model
from app.models.room_work import RoomRequest
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.chat.image_description_usage import (
    ImageDescriptionBilling,
    claim_image_description_usage,
    settle_image_description_usage,
)
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.services.room_router_usage import reserve_room_router_call, settle_room_router_call
from app.services.room_usage import RoomSpend, room_spend
from app.services.user_service import ActiveConversationRunConflict, delete_user
from app.tenancy.room_usage_markers import record_unmetered_room_call
from tests.authz.e01_support import OTHER_USER_ID
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import make_direct_work
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_room_physical_usage import _metered


async def test_account_cascade_preserves_request_subtotal_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkpoint = AsyncMock()
    monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", checkpoint)
    with rls_lab() as lab:
        engine = create_async_engine(async_url(lab.admin_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as db:
                rows = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID)
                rows.room.user_id = OTHER_USER_ID
                requester, conversation = rows.actor.user_id, rows.conversation.id
                room, request, assignment = rows.room.id, rows.request.id, rows.assignment.id
                await db.commit()
                with pytest.raises(ActiveConversationRunConflict):
                    await delete_user(db, requester)
                await db.rollback()
                checkpoint.assert_not_awaited()
                await db.refresh(rows.run)
                await db.refresh(rows.agent)
                await record_unmetered_room_call(
                    db,
                    run_id=rows.run.id,
                    room_id=room,
                    request_id=request,
                    assignment_id=assignment,
                )
                rows.run.status, rows.run.is_active = "completed", False
                await persist_run_metrics_and_usage(
                    db, run=rows.run, snapshot=_metered(None), model_name="unpriced"
                )
                billing = ImageDescriptionBilling(
                    "caption", "personal", Decimal("0.01"), Decimal("0.03")
                )
                for settle in (True, False):
                    receipt = uuid4()
                    token = claim_image_description_usage(
                        db,
                        receipt_id=receipt,
                        run_id=rows.run.id,
                        model_id=rows.agent.model_id,
                        billing=billing,
                    )
                    await db.flush()
                    if settle:
                        from tests.llm_gateway.image_charge import book_image

                        await db.commit()
                        await book_image(
                            sessions, rows.actor, rows.run, rows.agent.model_id, receipt, billing
                        )
                        for expected in (True, False):
                            assert (
                                await settle_image_description_usage(
                                    db,
                                    context=rows.actor,
                                    run_id=rows.run.id,
                                    receipt_id=receipt,
                                    settlement_token=token,
                                    input_tokens=2,
                                    output_tokens=3,
                                )
                                is expected
                            )
                await db.commit()
                before = await room_spend(db, room_id=room, request_id=request)
                assert before.priced_usd == Decimal("0.11")
                assert before.unpriced_count == 2
                assert before.pending_count == 1
                assert before.total_tokens > 5
                async with sessions() as settlement:
                    await settlement.execute(
                        select(ImageDescriptionCharge.id)
                        .where(ImageDescriptionCharge.run_id == rows.run.id)
                        .with_for_update()
                    )
                    with pytest.raises(ActiveConversationRunConflict, match="settlement"):
                        await delete_user(db, requester)
                    await db.rollback()
                    checkpoint.assert_not_awaited()
                await delete_user(db, requester)
                await db.commit()
                await delete_user(db, requester)
                await db.commit()
            async with sessions() as db:
                assert await db.get(User, requester) is None
                assert await db.get(Conversation, conversation) is None
                assert (
                    await db.scalar(select(TokenUsage.id).where(TokenUsage.room_id == room)) is None
                )
                assert await db.get(RoomRequest, request) is not None
                assert await room_spend(db, room_id=room, request_id=request) == before
                assert await room_spend(db, room_id=room) == before
                assert await room_spend(
                    db, room_id=room, viewer=unit_context(OTHER_USER_ID)
                ) == RoomSpend(Decimal(0), 0, 0, 0)
        finally:
            await engine.dispose()


async def test_router_receipt_settles_after_the_requester_is_erased() -> None:
    with rls_lab() as lab:
        engine = create_async_engine(async_url(lab.admin_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as db:
                work = await make_direct_work(db, agent_count=0)
                work.room.user_id = OTHER_USER_ID
                root = RoomRequest(
                    room_id=work.room.id,
                    tenant_id=work.actor.tenant_id,
                    org_id=work.actor.org_id,
                    requester_user_id=work.actor.user_id,
                    member_period_id=work.period.id,
                    message_id=work.message.id,
                )
                model = Model(
                    model_name="router",
                    display_name="Router",
                    provider="openai",
                    cost_per_input_token=Decimal("0.01"),
                    cost_per_output_token=Decimal("0.02"),
                )
                db.add_all([root, model])
                await db.flush()
                call = {"room_id": root.room_id, "request_id": root.id, "call_id": uuid4()}
                assert await reserve_room_router_call(
                    db, context=work.actor, model=model, credential_scope="tenant", **call
                )
                await db.commit()
                await delete_user(db, work.actor.user_id)
                await db.commit()
            async with sessions() as db:
                assert await db.get(User, work.actor.user_id) is None
                for expected in (True, False):
                    assert (
                        await settle_room_router_call(
                            db,
                            context=work.actor,
                            prompt_tokens=3,
                            completion_tokens=4,
                            **call,
                        )
                        is expected
                    )
                    await db.commit()
                assert await room_spend(db, room_id=work.room.id) == RoomSpend(
                    Decimal("0.11"), 0, 0, 7
                )
                posting = await db.get_one(TokenUsage, call["call_id"])
                assert posting.caller_user_id is None
                assert posting.room_request_id == root.id
                assert not (await db.scalars(select(DailySpendUser))).all()
                model_spend = (await db.scalars(select(DailySpendModel))).one()
                assert model_spend.request_count == 1 and model_spend.total_cost_usd == Decimal(
                    "0.11"
                )
        finally:
            await engine.dispose()
