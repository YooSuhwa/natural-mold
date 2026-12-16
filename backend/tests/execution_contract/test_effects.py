from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner
from app.chat_recovery.receipts import (
    ToolDispatch,
    ToolRecoveryBlocked,
    confirm_dispatch,
    reserve_dispatch,
)
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.execution_contract import Attempt, Effect
from app.services.execution_contract.effects import mark_uncertain
from tests.execution_contract.test_access import running


async def owned(db):
    run, actor = await running(db)
    run.metadata_json = {"execution_contract_version": 1}
    fence = claim_run_owner(run, "worker1")
    await db.commit()
    return run, actor, fence


async def test_g05_child_storage_and_logical_replay(db):
    run, actor, fence = await owned(db)
    child = uuid4()
    task = ConversationChildTask(
        id=child,
        run_id=run.id,
        current_run_id=run.id,
        tool_call_id="delegate",
        child_agent_id=actor.actor_agent_id,
        role="assistant",
        checkpoint_ns="child",
        status="running",
    )
    db.add(task)
    await db.commit()
    call = ToolDispatch("same", "lookup", "a" * 64, True)
    for tool in [call, replace(call, child_id=child)]:
        assert await reserve_dispatch(fence, tool) is None
        await confirm_dispatch(fence, tool, {"ok": True})
        assert await reserve_dispatch(fence, tool) == {"ok": True}
    assert await db.scalar(select(func.count()).select_from(Effect)) == 2
    assert await db.scalar(select(func.count()).select_from(Attempt)) == 2
    assert await db.scalar(select(func.count()).select_from(ConversationRunToolReceipt)) == 2
    with pytest.raises(ToolRecoveryBlocked):
        await reserve_dispatch(fence, replace(call, arguments_sha256="b" * 64))


async def test_g06_lost_response_and_stale_owner(db):
    run, _, old = await owned(db)
    write = ToolDispatch("post", "send", "a" * 64, False)
    assert await reserve_dispatch(old, write) is None
    await mark_uncertain(db, run.id, old.generation)
    new = claim_run_owner(run, "worker2")
    await db.commit()
    with pytest.raises(RunOwnershipLost):
        await confirm_dispatch(old, write, None)
    with pytest.raises(ToolRecoveryBlocked):
        await reserve_dispatch(new, write)
    with pytest.raises(ToolRecoveryBlocked):
        await reserve_dispatch(new, replace(write, call_id="not-started"))
    assert (await db.scalars(select(Effect.state))).all() == ["unknown"]
    assert await db.scalar(select(ConversationRunToolReceipt.status)) == "started"


async def test_g06_auth_rejected_never_sends_twice(db):
    run, _, old = await owned(db)
    call = ToolDispatch("post", "send", "a" * 64, False)
    assert await reserve_dispatch(old, call) is None
    await confirm_dispatch(old, call, {"rejected": True}, status="auth_rejected")
    new = claim_run_owner(run, "worker2")
    await db.commit()
    assert await reserve_dispatch(new, call) == {"rejected": True}
