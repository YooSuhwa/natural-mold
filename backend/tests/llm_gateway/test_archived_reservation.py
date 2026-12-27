"""An organization archive does not cancel an admitted send or erase its budget."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import PreparedRunLease
from app.exceptions import AppError
from app.llm_gateway.contracts import CallSpec, LogicalCall, Route, RouteCall
from app.llm_gateway.ledger import PostgresLedger
from app.models.agent import Agent
from app.models.execution_contract import (
    Allocation,
    BudgetPeriod,
    Effect,
    ExecutionRequest,
    Reservation,
)
from app.models.model import Model
from app.models.organization import OrganizationMember
from app.services import prepared_trigger_entry
from app.services.execution_contract.identity import ContractError
from tests.authz import prepared_materialization_testkit as kit
from tests.authz import prepared_trigger_testkit as tkit
from tests.authz.test_prepared_trigger_entry import _archive
from tests.conftest import TestSession


@pytest.mark.parametrize("exhausted", [False, True], ids=["granted", "weekly-cap"])
async def test_admitted_trigger_reserves_against_the_archived_organization(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exhausted: bool
) -> None:
    seeded = await tkit.seed_trigger(db)
    context = seeded.graph.context
    agent = await db.get_one(Agent, seeded.graph.agent_id)
    model = await db.get_one(Model, agent.model_id)
    model.cost_per_input_token = model.cost_per_output_token = Decimal("0.00001")
    await db.commit()
    tkit.install(monkeypatch, tmp_path, seeded, {seeded.root_model: [AIMessage("완료")]})

    async def after_activation(lease: PreparedRunLease) -> None:
        assert lease.binding.agent_id == seeded.graph.agent_id
        async with TestSession.begin() as other:
            await _archive(other, seeded)
            member = await other.get_one(OrganizationMember, (context.org_id, context.user_id))
            member.monthly_spend_limit = Decimal("5")
            member.weekly_spend_limit = Decimal("0") if exhausted else Decimal("2")

    monkeypatch.setattr(prepared_trigger_entry, "_no_schedule", after_activation)
    accepted = await tkit.execute(seeded)
    (result,) = await tkit.trigger_runs(seeded)
    assert accepted is not None and accepted.id == result.id
    charges = (
        select(Reservation)
        .join(Effect, Effect.effect_id == Reservation.effect_id)
        .join(ExecutionRequest, ExecutionRequest.request_id == Effect.request_id)
        .where(
            ExecutionRequest.source_id == str(result.conversation_run_id),
            ExecutionRequest.caller_user_id == context.user_id,
            ExecutionRequest.org_id == context.org_id,
        )
    )
    async with TestSession() as review:
        if exhausted:
            assert (result.status, result.error_message) == ("failed", "quota_exceeded")
            assert not kit.SENDS
            assert await review.scalar(charges) is None
            return
        assert result.status == "success" and result.output_preview == "완료"
        assert [seeded.root_model] == kit.SENDS
        hold = (await review.scalars(charges)).one()
        assert hold.billing_kind == "member" and hold.max_amount > 0
        assert hold.state == "settled" and hold.actual_amount is not None
        periods = await review.scalars(
            select(BudgetPeriod.period_kind)
            .join(Allocation, Allocation.period_id == BudgetPeriod.period_id)
            .where(Allocation.reservation_id == hold.reservation_id, BudgetPeriod.axis == "user")
        )
        assert set(periods) == {"week", "month"}
    assert await tkit.execute(seeded) is None


async def test_archive_exception_ends_with_the_matching_lease(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = await tkit.seed_trigger(db)
    tkit.install(monkeypatch, tmp_path, seeded, {seeded.root_model: [AIMessage("완료")]})
    captured: list[PreparedRunLease] = []

    async def archive(lease: PreparedRunLease) -> None:
        captured.append(lease)
        async with TestSession.begin() as other:
            await _archive(other, seeded)

    monkeypatch.setattr(prepared_trigger_entry, "_no_schedule", archive)
    accepted = await tkit.execute(seeded)
    assert accepted is not None and accepted.status == "success"
    [lease] = captured
    b = lease.binding
    spec = CallSpec("trigger", b.tenant_id, b.org_id, b.user_id, b.agent_id, b.run_id)
    route = Route("anthropic", seeded.root_model, "fixture")

    def request(origin: CallSpec) -> RouteCall:
        return RouteCall(LogicalCall(), origin, route, 1, 1, sends=1)

    with pytest.raises(ContractError, match="denied"):
        await PostgresLedger(TestSession).open(request(spec))
    previous = PostgresLedger(TestSession, prepared=lambda: lease)
    with pytest.raises(ContractError, match="denied"):
        await previous.open(request(replace(spec, run_id=uuid4())))
    with pytest.raises(AppError) as ended:
        await previous.open(request(spec))
    assert ended.value.code == "organization_unavailable"
