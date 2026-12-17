from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.hooks.base import ModelCharge
from app.models.execution_contract import ChargeLink, Reservation
from app.models.team import Team
from app.services.execution_contract.budget import Quote
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.team.delivery import confirm, dispatch, prepare
from app.team.messages import send
from tests.test_team_messages import setup

pytestmark = pytest.mark.usefixtures("enable_team_messaging")

QUOTE = Quote(Decimal(8), "v1", "fixture")


@pytest.mark.usefixtures("quoted_team_budget")
async def test_only_committed_claim_can_be_consumed(db):
    root, a, b = await setup(db)
    m = await send(db, a, "one", "question", "어느 나라?", to=root.task_id, required=True)
    await db.commit()
    d = await prepare(db, root, m.id, QUOTE)
    await db.commit()
    assert (await prepare(db, root, m.id, QUOTE)).id == d.id
    await db.commit()
    item = await dispatch(db, root, m.id)
    await db.commit()
    assert str(m.id) in item.body and "어느 나라?" in item.body
    with pytest.raises(ContractError):
        await dispatch(db, root, m.id)
    await confirm(db, root, item, "saved")
    await db.commit()
    await confirm(db, root, item, "saved")
    await db.commit()
    assert m.state == "consumed" and m.read_at
    unknown = await reconcile(db, item.attempt_id, Evidence("unknown", ""))
    assert unknown.accounting_state == "unknown"
    event = Line.measured(ModelCharge(uuid4(), 5, 3, 2, None, datetime.now(UTC).date()))
    for _ in range(2):
        assert (
            await reconcile(db, item.attempt_id, Evidence("charged", "provider"), (event,))
        ).actual == 2
        await db.commit()
    assert len((await db.scalars(select(ChargeLink))).all()) == 1


@pytest.mark.usefixtures("quoted_team_budget")
async def test_budget_required_and_insufficient_balance(db):
    root, a, b = await setup(db)
    m = await send(db, a, "one", "question", "어느 나라?", to=root.task_id)
    team = await db.get_one(Team, root.team_id)
    for cap in [None, Decimal(0), Decimal(7)]:
        team.budget = cap
        await db.commit()
        with pytest.raises(ContractError):
            await prepare(db, root, m.id, QUOTE)
        assert await db.scalar(select(Reservation)) is None


@pytest.mark.parametrize("sent", [True, False])
@pytest.mark.usefixtures("quoted_team_budget")
async def test_cancel_fences_unsent_and_keeps_uncertain_cost(db, sent):
    from app.models.conversation_run import ConversationRun
    from app.services.conversation_run_state import transition_run

    root, a, b = await setup(db)
    m = await send(db, a, "one", "question", "한도?", to=root.task_id, required=True)
    await db.commit()
    d = await prepare(db, root, m.id, QUOTE)
    await db.commit()
    if sent:
        await dispatch(db, root, m.id)
        await db.commit()
    run = await db.get_one(ConversationRun, root.fence.run_id, with_for_update=True)
    await transition_run(db, run, "canceling")
    await transition_run(db, run, "canceled", cancellation_ack_worker_id="worker1")
    await db.commit()
    await db.refresh(d)
    assert not d.active and d.state == ("review" if sent else "canceled")
    assert (await db.get_one(Reservation, d.reservation_id, populate_existing=True)).state == (
        "unknown" if sent else "released"
    )
    assert m.decision == "canceled"
    assert (await db.get_one(Team, root.team_id)).closed


async def test_expire_accepted_and_unanswered_questions_separately(db):
    from datetime import timedelta

    from app.models.team import Task
    from app.team.lifecycle import settle
    from app.team.messages import wait_for_reply

    root, a, b = await setup(db)
    team = await db.get_one(Team, root.team_id)
    q = await send(db, a, "one", "question", "계속?", to=root.task_id, required=True)
    optional = await send(db, b, "other", "question", "범위?", to=root.task_id)
    await wait_for_reply(db, a, q.id, checkpoint="saved", interrupt="reply")
    answer = await send(db, root, "r", "reply", "진행", question_id=q.id)
    q.expires_at = optional.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    await settle(db, team)
    assert optional.decision == "expired" and team.held_replies == 0
    assert q.decision == "reply" and answer.state == "resume"
    q.consume_before = answer.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    for _ in range(2):
        await settle(db, team)
    assert answer.state == "expired" and q.accepted_at and not answer.read_at
    assert (await db.get_one(Task, a.task_id)).state == "expired"
    assert (await db.get_one(Task, b.task_id)).state == "running"


@pytest.mark.parametrize("first", ["connection", "approval"])
@pytest.mark.usefixtures("quoted_team_budget")
async def test_reply_cannot_clear_approval_connection_or_queue_pause(db, first):
    from app.models.conversation import Conversation
    from app.models.execution_contract import Continuation, ExecutionRequest
    from app.services.execution_contract.admission import wait_for
    from app.team.messages import wait_for_reply
    from tests.test_tool_connection_wait_queue_p8 import _enqueue, _hold, _release

    root, a, b = await setup(db)
    q = await send(db, a, "one", "question", "한도?", to=root.task_id, required=True)
    await wait_for_reply(db, a, q.id, checkpoint="cp", interrupt="reply")
    await db.commit()
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    team = await db.get_one(Team, root.team_id)
    req = await db.get_one(ExecutionRequest, team.request_id)
    await wait_for(db, req, "approval", "approval-1", "original", root.fence.run_id)
    await db.commit()
    approval = (await db.scalars(select(Continuation))).one()
    wait = await _hold(db, await _enqueue(db, conv.id, "connect"))
    answer = await send(db, root, "reply", "reply", "10", question_id=q.id)
    await db.commit()
    assert answer.state == "hold" and wait.status == "waiting" and approval.consumed_at is None
    assert q.accepted_at and not answer.read_at
    conv.queue_paused = True
    await db.commit()
    for reason in [first, "approval" if first == "connection" else "connection"]:
        if reason == "connection":
            await _release(db, wait)
        else:
            approval.consumed_at = datetime.now(UTC)
            await db.commit()
        with pytest.raises(ContractError):
            await prepare(db, a, answer.id, QUOTE)
    assert not (await db.scalar(select(Reservation)))
    conv.queue_paused = False
    await db.commit()
    delivery = await prepare(db, a, answer.id, QUOTE)
    await db.commit()
    assert delivery.interrupt == "reply"
    assert team.automatic == 1
    assert (await prepare(db, a, answer.id, QUOTE)).id == delivery.id
    assert team.automatic == 1


@pytest.mark.usefixtures("quoted_team_budget")
async def test_scheduler_expires_open_wait_before_repeated_sweep(db, monkeypatch):
    from datetime import timedelta

    from app import scheduler
    from app.models.team import Task
    from app.team.messages import wait_for_reply
    from tests.conftest import TestSession

    monkeypatch.setattr(scheduler, "async_session", TestSession)
    root, a, _ = await setup(db)
    q = await send(db, a, "expiry", "question", "범위?", to=root.task_id, required=True)
    await wait_for_reply(db, a, q.id, checkpoint="checkpoint", interrupt="question")
    await db.commit()
    receipt = await prepare(db, root, q.id, QUOTE)
    await db.commit()
    q.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    for _ in range(2):
        await scheduler.sweep_stale_conversation_runs()
        await db.refresh(q)
        await db.refresh(receipt)
        assert q.decision == "expired" and q.state == "expired"
        assert not receipt.active and receipt.state == "expired"
        hold = await db.get_one(Reservation, receipt.reservation_id, populate_existing=True)
        assert hold.state == "released"
        task = await db.get_one(Task, a.task_id, populate_existing=True)
        assert task.state == "expired" and task.waiting_for is None
        assert (await db.get_one(Team, root.team_id, populate_existing=True)).held_replies == 0
        await db.commit()


@pytest.mark.parametrize(
    "axis", ["company", "organization", "weekly", "monthly", "agent", "execution", "reserved"]
)
@pytest.mark.parametrize("amount", [Decimal("0"), Decimal("0.40")])
async def test_default_budget_is_only_a_ceiling(db, axis, amount):
    from app.config import settings
    from app.models.agent import Agent
    from app.models.conversation_run import ConversationRun
    from app.models.organization import Organization, OrganizationMember, Tenant

    root, child, _ = await setup(db)
    team = await db.get_one(Team, root.team_id)
    assert settings.team_messaging_budget == Decimal(1)
    team.budget = settings.team_messaging_budget
    ctx = root.fence.tenant
    if axis == "company":
        (await db.get_one(Tenant, ctx.tenant_id)).limits = {"monthly_spend_limit": str(amount)}
    elif axis == "organization":
        (await db.get_one(Organization, ctx.org_id)).monthly_spend_limit = amount
    elif axis in ("weekly", "monthly"):
        user = await db.get_one(OrganizationMember, (ctx.org_id, ctx.user_id))
        if axis == "weekly":
            user.weekly_spend_limit = amount
        else:
            user.monthly_spend_limit = amount
    elif axis == "agent":
        run = await db.get_one(ConversationRun, root.fence.run_id)
        (await db.get_one(Agent, run.agent_id)).monthly_spend_limit = amount
    elif axis == "execution":
        team.budget = amount
    await db.commit()
    if axis == "reserved":
        first = await send(db, child, "r1", "report", "첫 번째", to=root.task_id)
        await db.commit()
        await prepare(db, root, first.id, Quote(Decimal(1) - amount, "v1", "fixture"))
        await db.commit()
        receipt = await dispatch(db, root, first.id)
        await db.commit()
        await confirm(db, root, receipt, "checkpoint")
        await db.commit()
    second = await send(db, child, "r2", "report", "다음", to=root.task_id)
    await db.commit()
    with pytest.raises(ContractError, match="budget_exceeded|budget_required"):
        await prepare(db, root, second.id, Quote(Decimal("0.50"), "v1", "fixture"))
    await db.rollback()
    held = (await db.scalars(select(Reservation))).all()
    assert [r.max_amount for r in held] == ([Decimal(1) - amount] if axis == "reserved" else [])


@pytest.mark.parametrize("kind", ["approval", "connection"])
async def test_default_budget_cannot_supply_consent(db, kind):
    from app.config import settings
    from app.models.execution_contract import Attempt, Continuation, ExecutionRequest
    from app.services.execution_contract.admission import wait_for

    root, child, _ = await setup(db)
    team = await db.get_one(Team, root.team_id)
    team.budget = settings.team_messaging_budget
    assert team.budget == Decimal(1)
    report = await send(db, child, "r", "report", "검토 요청", to=root.task_id)
    await db.commit()
    request = await db.get_one(ExecutionRequest, team.request_id)
    await wait_for(db, request, kind, "pending", "original", root.fence.run_id)
    await db.commit()
    with pytest.raises(ContractError):
        await prepare(db, root, report.id, Quote(Decimal("0.01"), "v1", "fixture"))
    assert (await db.scalars(select(Continuation))).one().consumed_at is None
    assert not report.read_at
    assert not await db.scalar(select(Reservation))
    assert not await db.scalar(select(Attempt))


@pytest.mark.parametrize("cap", [None, Decimal(0)])
async def test_budget_stop_blocks_active_sends_and_prepaid_dispatch_until_restored(
    db, monkeypatch, cap
):
    from app.config import settings
    from app.models.execution_contract import Attempt

    root, child, _ = await setup(db)
    team = await db.get_one(Team, root.team_id)
    team.budget = settings.team_messaging_budget
    report = await send(db, child, "r", "report", "첫 번째", to=root.task_id)
    await db.commit()
    delivery = await prepare(db, root, report.id, Quote(Decimal("0.01"), "v1", "fixture"))
    await db.commit()
    with monkeypatch.context() as patch:
        patch.setattr(settings, "team_messaging_budget", cap)
        with pytest.raises(ContractError, match="budget_required"):
            await send(db, child, "r2", "report", "두 번째", to=root.task_id)
        with pytest.raises(ContractError, match="budget_required"):
            await dispatch(db, root, report.id)
        assert not await db.scalar(select(Attempt))
        assert not report.read_at and delivery.state == "reserved"
    await dispatch(db, root, report.id)
    assert len((await db.scalars(select(Attempt))).all()) == 1
    assert len((await db.scalars(select(Reservation))).all()) == 1
