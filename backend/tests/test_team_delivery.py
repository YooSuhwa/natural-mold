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

QUOTE = Quote(Decimal(8), "v1", "fixture")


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
