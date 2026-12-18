from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models.execution_contract import Continuation, ExecutionRequest
from app.services.execution_contract.admission import consume, wait_for
from app.services.execution_contract.chat import _resume, continuing_connection
from app.services.execution_contract.identity import ContractError
from app.team.parking import permitted_parent
from tests.execution_contract.test_effects import owned


@pytest.mark.parametrize("kind", ["approval", "team_reply"])
async def test_same_decision_cannot_consume_another_wait_or_resume_twice(db, kind):
    run, actor, _ = await owned(db)
    request = await db.get_one(ExecutionRequest, actor.request_id)
    request.state = "waiting"
    await wait_for(db, request, kind, str(uuid4()), "same", run.id)
    await db.flush()
    other = await db.scalar(select(Continuation).filter_by(request_id=request.request_id))
    token = permitted_parent.set(run.id if kind == "team_reply" else None)
    try:
        event = await _resume(db, request, run.id, "same")
        assert event.kind == kind
        with pytest.raises(ContractError, match="stale"):
            await consume(db, request, event, uuid4())
        assert request.state == "waiting" and other.consumed_at is None
        await wait_for(db, request, kind, str(run.id), "same", run.id)
        await db.flush()
        successor = uuid4()
        assert await consume(db, request, event, successor) == successor
        assert await consume(db, request, event, uuid4()) == successor
        assert other.consumed_at is None and request.state == "running"
    finally:
        permitted_parent.reset(token)


async def test_team_event_and_connection_claim_are_mutually_exclusive(db):
    run, actor, _ = await owned(db)
    request = await db.get_one(ExecutionRequest, actor.request_id)
    token = permitted_parent.set(run.id)
    try:
        with continuing_connection(uuid4(), uuid4()), pytest.raises(ContractError, match="stale"):
            await _resume(db, request, run.id, "reply")
        with pytest.raises(ContractError, match="stale"):
            await _resume(db, request, uuid4(), "reply")
    finally:
        permitted_parent.reset(token)
