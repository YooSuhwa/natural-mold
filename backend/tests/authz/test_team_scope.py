from uuid import uuid4

import pytest
from sqlalchemy import select

from app.authz.team_scope import participant_matches_team, spend_matches_run
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Participant
from app.models.spend_event import SpendEvent
from app.models.team import Team
from tests.test_team_messages import setup

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


@pytest.mark.parametrize("column", ["tenant_id", "org_id", "user_id"])
async def test_team_requires_the_original_caller_scope(db, column):
    root, *_ = await setup(db)
    team, actor = await root.begin(db)
    match = (
        select(Team.id)
        .join(Participant, participant_matches_team())
        .where(Participant.participant_id == actor.participant.participant_id)
    )
    assert await db.scalar(match) == team.id
    setattr(team, column, uuid4())
    await db.flush()
    assert await db.scalar(match) is None


async def test_measured_spend_belongs_to_this_tenant_org_member_and_agent(db):
    root, *_ = await setup(db)
    _, actor = await root.begin(db)
    run = actor.run
    scope = {
        "tenant_id": run.tenant_id,
        "org_id": run.org_id,
        "user_id": run.user_id,
        "agent_id": run.agent_id,
    }
    expected = uuid4()
    db.add(SpendEvent(event_id=expected, **scope))
    for column in scope:
        db.add(SpendEvent(event_id=uuid4(), **{**scope, column: uuid4()}))
    await db.flush()
    match = (
        select(SpendEvent.event_id)
        .join(ConversationRun, spend_matches_run())
        .where(ConversationRun.id == run.id)
    )
    assert (await db.scalars(match)).all() == [expected]
    recorded = select(SpendEvent.event_id).where(spend_matches_run(run))
    assert (await db.scalars(recorded)).all() == [expected]
