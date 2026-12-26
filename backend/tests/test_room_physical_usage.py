"""Bill the original requester and physical Room assignment even after a turnover."""

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_metrics import RunMetricsAccumulator, RunMetricsSnapshot
from app.agent_runtime.run_metrics_types import TerminalRunState
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work_execution import RoomAssignmentRun
from app.models.token_usage import TokenUsage
from app.services.chat.image_description_usage import (
    ImageDescriptionBilling,
    claim_image_description_usage,
    settle_image_description_usage,
)
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.services.room_usage import RoomSpend, room_spend
from app.tenancy.attribution import AttributionNotLoadedError, attribute_run, run_usage_columns
from app.tenancy.room_usage_markers import record_unmetered_room_call
from tests.authz.e01_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.room_execution_fixture import next_room_attempt, seed_unit_room_execution


def _metered(
    price: float | None, state: TerminalRunState = "completed", *, complete: bool = True
) -> RunMetricsSnapshot:
    metrics = RunMetricsAccumulator(started_at=None, complete_event_capture=complete)
    metrics.record_private_model_usage(
        "model-call",
        {"usage_metadata": {"input_tokens": 10, "output_tokens": 4, "estimated_cost": price}},
    )
    return metrics.finalize(state)


async def test_old_physical_run_and_auxiliary_receipts_settle_after_reassignment(
    db: AsyncSession,
) -> None:
    old = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID)
    billing = ImageDescriptionBilling("caption", "personal", Decimal("0.01"), Decimal("0.03"))
    receipts = {}
    for _ in range(2):
        receipt_id = uuid4()
        receipts[receipt_id] = claim_image_description_usage(
            db,
            receipt_id=receipt_id,
            run_id=old.run.id,
            model_id=old.agent.model_id,
            billing=billing,
        )
    await db.commit()
    current = await next_room_attempt(db, old)
    assert current.conversation.id == old.conversation.id
    assert not old.assignment.is_current and current.assignment.is_current
    assert await room_spend(db, room_id=old.room.id) == RoomSpend(Decimal(0), 1, 3, 0)
    for outside_scope in (
        replace(old.actor, org_id=uuid4()),
        replace(old.actor, tenant_id=uuid4()),
    ):
        assert await room_spend(db, room_id=old.room.id, viewer=outside_scope) == RoomSpend(
            Decimal(0), 0, 0, 0
        )

    for snapshot in (_metered(0.13, "canceled"), _metered(99, "canceled")):
        await persist_run_metrics_and_usage(db, run=old.run, snapshot=snapshot, model_name="first")
        await db.commit()
    from tests.conftest import TestSession
    from tests.llm_gateway.image_charge import book_image

    for receipt_id, token in receipts.items():
        assert not await settle_image_description_usage(
            db,
            context=old.actor,
            run_id=old.run.id,
            receipt_id=receipt_id,
            settlement_token=token,
            input_tokens=2,
            output_tokens=3,
        )
        await db.commit()
        await book_image(TestSession, old.actor, old.run, old.agent.model_id, receipt_id, billing)
        for first_posting in (True, False):
            accepted = await settle_image_description_usage(
                db,
                context=old.actor,
                run_id=old.run.id,
                receipt_id=receipt_id,
                settlement_token=token,
                input_tokens=2,
                output_tokens=3,
            )
            assert accepted is first_posting

    current.run.status, current.run.is_active = "completed", False
    await persist_run_metrics_and_usage(
        db, run=current.run, snapshot=_metered(0.50), model_name="second"
    )
    await db.commit()
    usages = (await db.scalars(select(TokenUsage).where(TokenUsage.room_id == old.room.id))).all()
    assert len(usages) == 4
    keyed = {row.run_id: row for row in usages if row.run_id is not None}
    assert keyed[old.run.id].room_assignment_id == old.assignment.id
    assert keyed[current.run.id].room_assignment_id == current.assignment.id
    assert keyed[old.run.id].estimated_cost == Decimal("0.13")
    auxiliary = {
        row.id: (row.auxiliary_run_id, row.room_assignment_id, row.estimated_cost)
        for row in usages
        if row.auxiliary_run_id is not None
    }
    assert auxiliary == {key: (old.run.id, old.assignment.id, Decimal("0.11")) for key in receipts}
    assert all(
        row.room_request_id == old.request.id and row.caller_user_id == old.actor.user_id
        for row in usages
    )
    assert await room_spend(db, room_id=old.room.id, request_id=old.request.id) == RoomSpend(
        Decimal("0.85"), 0, 0, 38
    )
    assert await room_spend(
        db, room_id=old.room.id, viewer=unit_context(OTHER_USER_ID)
    ) == RoomSpend(Decimal(0), 0, 0, 0)


@pytest.mark.parametrize("mode", ["fixed", "per_user"])
async def test_resume_posts_distinct_bill_for_same_assignment_and_frozen_identity(
    db: AsyncSession, mode: str
) -> None:
    rows = await seed_unit_room_execution(
        db, waiting_approval=True, agent_owner_id=OTHER_USER_ID, identity_mode=mode
    )
    resume = ConversationRun(
        **attribute_run("chat", rows.actor, rows.agent).run_columns(),
        user_id=rows.actor.user_id,
        agent_id=rows.agent.id,
        conversation_id=rows.conversation.id,
        parent_run_id=rows.run.id,
        source="resume",
        status="completed",
    )
    db.add(resume)
    await db.flush()
    with pytest.raises(AttributionNotLoadedError):
        await run_usage_columns(db, resume)
    decision = ConversationRunInput(
        conversation_id=rows.conversation.id,
        agent_id=rows.agent.id,
        user_id=rows.actor.user_id,
        client_request_id=str(resume.id),
        source="resume",
        status="claimed",
        position=2,
        input_payload={},
        run_id=resume.id,
    )
    db.add(decision)
    await db.flush()
    db.add(
        RoomAssignmentRun(
            room_id=rows.room.id,
            org_id=rows.actor.org_id,
            tenant_id=rows.actor.tenant_id,
            request_id=rows.request.id,
            task_id=rows.task.id,
            assignment_id=rows.assignment.id,
            binding_id=rows.binding.id,
            conversation_id=rows.conversation.id,
            parent_run_id=rows.run.id,
            run_id=resume.id,
            input_id=decision.id,
            request_run_number=2,
        )
    )
    await db.flush()
    rows.agent.identity_mode = "per_user" if mode == "fixed" else "fixed"
    for run, sample in ((rows.run, _metered(None, "interrupted")), (resume, _metered(0.11))):
        await persist_run_metrics_and_usage(db, run=run, snapshot=sample, model_name="chat")
    await db.commit()
    bills = (await db.scalars(select(TokenUsage).where(TokenUsage.room_id == rows.room.id))).all()
    assert {bill.run_id for bill in bills} == {rows.run.id, resume.id}
    for bill in bills:
        assert (
            bill.room_assignment_id == rows.assignment.id
            and bill.room_request_id == rows.request.id
        )
        assert bill.run_source == "CHAT" and bill.invoker_type == "user"
        assert bill.caller_user_id == rows.actor.user_id
        assert bill.resource_owner_user_id == OTHER_USER_ID
        assert bill.credential_subject_user_id == (
            OTHER_USER_ID if mode == "fixed" else rows.actor.user_id
        )
        if bill.run_id == resume.id:
            assert bill.on_behalf_of_user_id == bill.credential_subject_user_id
    assert await room_spend(db, room_id=rows.room.id) == RoomSpend(Decimal("0.11"), 1, 0, 28)


async def test_incomplete_terminal_usage_survives_pending_guard_exclusion(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.status = "canceling"
    receipt = uuid4()
    claim_image_description_usage(
        db,
        receipt_id=receipt,
        run_id=rows.run.id,
        model_id=rows.agent.model_id,
        billing=ImageDescriptionBilling("caption", "tenant", Decimal("0.1"), Decimal("0.2")),
    )
    await db.flush()
    assert await room_spend(db, room_id=rows.room.id) == RoomSpend(Decimal(0), 0, 2, 0)
    assert await room_spend(
        db, room_id=rows.room.id, exclude_pending_run_id=rows.run.id
    ) == RoomSpend(Decimal(0), 0, 1, 0)
    rows.run.status, rows.run.is_active = "stale", False
    await db.flush()
    assert await room_spend(
        db, room_id=rows.room.id, exclude_pending_run_id=rows.run.id
    ) == RoomSpend(Decimal(0), 1, 1, 0)
    await persist_run_metrics_and_usage(
        db, run=rows.run, snapshot=_metered(0.27, "stale", complete=False), model_name="partial"
    )
    assert await room_spend(
        db, room_id=rows.room.id, exclude_pending_run_id=rows.run.id
    ) == RoomSpend(Decimal("0.27"), 1, 1, 14)


async def test_unmetered_provider_sends_survive_a_fully_priced_primary(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.status, rows.run.is_active = "running", True
    await db.flush()
    ids = {"run_id": rows.run.id, "room_id": rows.room.id, "request_id": rows.request.id}
    with pytest.raises(PermissionError):
        await record_unmetered_room_call(db, **ids, assignment_id=uuid4())
    for _ in range(2):
        await record_unmetered_room_call(db, **ids, assignment_id=rows.assignment.id)
    await db.commit()
    assert await room_spend(db, room_id=rows.room.id, exclude_pending_run_id=rows.run.id) == (
        RoomSpend(Decimal(0), 2, 0, 0)
    )
    rows.run.status, rows.run.is_active = "completed", False
    await persist_run_metrics_and_usage(
        db, run=rows.run, snapshot=_metered(0.25), model_name="priced"
    )
    with pytest.raises(PermissionError):
        await record_unmetered_room_call(db, **ids, assignment_id=rows.assignment.id)
    assert await room_spend(db, room_id=rows.room.id) == RoomSpend(Decimal("0.25"), 2, 0, 14)
