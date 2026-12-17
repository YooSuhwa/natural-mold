from uuid import uuid4

import pytest

from app.models.conversation import Conversation
from app.models.team import Task
from app.services.execution_contract.identity import ContractError
from app.team.history import Choice, decide, history
from app.team.messages import request_user_decision, send
from tests.test_team_messages import setup


@pytest.mark.parametrize(
    ("required", "choice", "outcome"),
    [(False, "skip", "skip"), (True, "stop", "canceled"), (True, "answer", "decision")],
)
async def test_user_decision_is_exclusive_and_scoped(db, required, choice, outcome):
    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    assert not (await history(db, ctx, conv))["messages"]
    q = await send(db, a, "ask", "question", "목표?", to=b.task_id, required=required)
    await request_user_decision(db, b, q.id, "제품 범위를 정해 주세요.")
    await db.commit()
    original = await history(db, ctx, conv)
    assert original["messages"][0]["pending"]
    with pytest.raises(ContractError):
        await send(db, b, "late", "reply", "서울", question_id=q.id)
    args = Choice(version=q.version, action=choice, text="국내" if choice == "answer" else "")
    with pytest.raises(ContractError):
        await decide(db, ctx, uuid4(), root.team_id, q.id, args)
    if required:
        with pytest.raises(ContractError):
            await decide(
                db, ctx, conv.id, root.team_id, q.id, Choice(version=q.version, action="skip")
            )
    await decide(db, ctx, conv.id, root.team_id, q.id, args)
    await db.commit()
    assert q.decision == outcome
    with pytest.raises(ContractError):
        await decide(db, ctx, conv.id, root.team_id, q.id, args)
    latest = await history(db, ctx, conv)
    assert not latest["messages"][0]["pending"] and latest["cursor"] != original["cursor"]
    assert (await db.get_one(Task, b.task_id)).state == "running"
    conv.active_branch_checkpoint_id = "new"
    await db.commit()
    assert (await history(db, ctx, conv))["messages"] == []


async def test_missing_admission_pin_hides_both_sides(db):
    from sqlalchemy import delete

    from app.models.agent_lifecycle import ConversationRunAgent

    root, a, b = await setup(db)
    ctx = root.fence.tenant
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    await send(db, a, "scope", "question", "국내만?", to=b.task_id)
    await db.commit()
    assert len((await history(db, ctx, conv))["messages"]) == 1
    await db.execute(delete(ConversationRunAgent).where(ConversationRunAgent.role == "subagent"))
    await db.commit()
    assert not (await history(db, ctx, conv))["messages"]
