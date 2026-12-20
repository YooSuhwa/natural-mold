from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.async_tasks.results import deliver_result
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyDelivery, MoldyRequest
from app.schemas.moldy import MainContext
from app.services import conversation_run_steers
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.moldy_context import record_main_branch
from app.services.moldy_handover import mark_pressure
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_handover import follow
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import HOME, SESSIONS
from tests.test_moldy_sessions import configured as configured
from tests.test_returned_turns import config


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize(
    "change", ["valid", "race", "branch", "return", "missing", "policy", "after"]
)
async def test_result_keeps_its_source_and_uses_only_a_verified_successor(
    db, client, main_run, ended, monkeypatch, change
):
    original = ended.parent_conversation_id
    parent = await db.get_one(ConversationRun, ended.parent_run_id)
    await mark_pressure(db, OWNER, parent, MainContext.model_validate(main_run["main"]))
    await db.commit()
    assert (await client.get(HOME)).json()["handover_required"]
    action = follow(main_run)

    async def advance():
        result = await client.post(SESSIONS, json=action)
        assert result.status_code == 200, result.text
        return UUID(result.json()["execution_conversation_id"])

    if change == "race":
        lock = conversation_run_steers.lock_steer_conversation
        switched = []

        async def during_lock(session, cid, ctx, **kwargs):
            if not switched:
                assert cid == original
                switched.append(await advance())
            return await lock(session, cid, ctx, **kwargs)

        monkeypatch.setattr(conversation_run_steers, "lock_steer_conversation", during_lock)
        assert await deliver_result(db, ended, OWNER) is None
        await db.commit()
        await db.refresh(ended)
        assert ended.result_owed and ended.result_delivered_run_id is None
        (current,) = switched
    else:
        current = await advance()
    assert original != current
    dest = await db.get_one(Conversation, current)

    async def switch(checkpoint):
        dest.active_branch_checkpoint_id = checkpoint
        await record_main_branch(db, dest, checkpoint)
        await db.commit()

    if change in ("branch", "return"):
        await switch("other-branch")
        if change == "return":
            await switch(None)
    if change == "missing":
        proof = (
            await db.scalars(
                select(MoldyRequest).filter_by(operation="session", execution_request_id=current)
            )
        ).one()
        await db.delete(proof)
        await db.commit()
    if change == "policy":
        await config(db, "mask")
        await db.commit()

    if change == "valid":
        from app.conversation_gate.ingress import RESULT_NOTICE
        from app.conversation_runs.inbox import AgentInput, admit_inbox_post
        from app.services.conversation_run_queue_persistence import InputSender

        forged = AgentInput(
            conversation_id=current,
            context=OWNER,
            source="subagent_result",
            text=RESULT_NOTICE,
            delivery_key=f"{ended.id}:{parent.id}:success",
            separate_turn=True,
            sender=InputSender(ended.child_conversation_id, parent.id, ended.id),
            details={"task-id": str(ended.id), "agent-name": "subagent", "status": "success"},
        )
        with pytest.raises(HTTPException) as wrong_run:
            await admit_inbox_post(db, forged)
        assert wrong_run.value.status_code == 404
        assert not await db.scalar(select(ConversationRunInput).filter_by(conversation_id=current))
        await db.commit()
    receipt = await deliver_result(db, ended, OWNER)
    await db.commit()
    assert ended.parent_conversation_id == original
    assert await deliver_result(db, ended, OWNER) is None
    inputs = (
        await db.scalars(
            select(ConversationRunInput).filter_by(
                sender_task_id=ended.id, source="subagent_result"
            )
        )
    ).all()
    if change in ("branch", "return", "missing", "policy"):
        assert not receipt and not inputs
        assert not await db.scalar(select(MoldyDelivery))
        return
    assert receipt and receipt.input and receipt.placement == "next_run"
    assert inputs == [receipt.input] and receipt.input.sender_run_id == ended.child_run_id
    assert receipt.input.conversation_id == current
    assert (await db.scalars(select(MoldyDelivery))).one().receipt == receipt.input.id
    with pytest.raises(HTTPException) as denied:
        await claim_next_input(db, context=OWNER, conversation_id=original)
    assert denied.value.status_code == 404
    await db.commit()
    if change == "after":
        await switch("different")
    claimed = await claim_next_input(db, context=OWNER, conversation_id=current)
    if change == "after":
        assert claimed is None
        await db.refresh(receipt.input)
        assert receipt.input.status == "canceled" and receipt.input.run_id is None
    else:
        assert claimed and claimed.input.id == receipt.input.id
        assert claimed.run.execution_contract_version == 1
