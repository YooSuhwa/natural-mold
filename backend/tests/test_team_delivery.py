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
