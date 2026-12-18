"""A replaced chat worker cannot claim or acknowledge an instruction on its old turn."""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner, run_fence_scope
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_steers import CONVERSATION_STEERS
from tests.sqlite_test_engine import TestSession
from tests.test_conversation_run_steers_service import _admit, _running

pytestmark = pytest.mark.usefixtures("steering_enabled")


async def test_replaced_worker_cannot_claim_or_confirm_a_steer(db: AsyncSession) -> None:
    run = await _running(db)
    original = claim_run_owner(run, "worker")
    steer = await _admit(db, run, "Use domestic suppliers")
    await db.commit()
    conversation_id, run_id = run.conversation_id, run.id

    async with TestSession() as other:
        locked = await other.get(ConversationRun, run_id, with_for_update=True)
        assert locked is not None
        successor = claim_run_owner(locked, original.worker_instance_id)
        await other.commit()
    assert successor.generation == original.generation + 1
    assert successor.owner_token != original.owner_token
    with run_fence_scope(original), pytest.raises(RunOwnershipLost):
        await CONVERSATION_STEERS.claim(db, conversation_id=conversation_id, run_id=run_id)
    await db.refresh(steer)
    assert steer.delivery_started_at is None
    with run_fence_scope(successor):
        claims = await CONVERSATION_STEERS.claim(db, conversation_id=conversation_id, run_id=run_id)
    assert [row.id for row in claims] == [steer.id]
    await db.commit()
    for invalid_fence in (
        original,
        replace(successor, owner_token=uuid4()),
        replace(successor, generation=original.generation),
        replace(successor, tenant=replace(successor.tenant, org_id=uuid4())),
    ):
        with run_fence_scope(invalid_fence), pytest.raises(RunOwnershipLost):
            await CONVERSATION_STEERS.confirm(
                db, conversation_id=conversation_id, run_id=run_id, steer_ids={steer.id}
            )
        await db.refresh(steer)
        assert steer.status == "pending" and steer.applied_at is None
    with run_fence_scope(successor):
        await CONVERSATION_STEERS.confirm(
            db, conversation_id=conversation_id, run_id=run_id, steer_ids={steer.id}
        )
    await db.refresh(steer)
    assert steer.status == "applied" and steer.applied_at is not None


async def test_chat_outside_worker_recovery_can_claim_and_confirm(db: AsyncSession) -> None:
    run = await _running(db)
    steer = await _admit(db, run, "Use domestic suppliers")
    await db.commit()
    with run_fence_scope(None):
        claims = await CONVERSATION_STEERS.claim(
            db, conversation_id=run.conversation_id, run_id=run.id
        )
        assert [row.id for row in claims] == [steer.id]
        await CONVERSATION_STEERS.confirm(
            db, conversation_id=run.conversation_id, run_id=run.id, steer_ids={steer.id}
        )
    await db.refresh(steer)
    assert steer.status == "applied"


async def test_current_worker_with_bound_child_can_apply_steers_once(db: AsyncSession) -> None:
    run = await _running(db)
    child = uuid4()
    run.execution_contract_version = 1
    owner = replace(
        claim_run_owner(run, "worker"),
        credentials=((uuid4(), "root-revision"),),
        child_credentials=((child, ((uuid4(), "child-revision"),)),),
        child_paths=(("root/research", child),),
    )
    first = await _admit(db, run, "Domestic only")
    second = await _admit(db, run, "Include the dates")
    await db.commit()
    conversation_id, run_id = run.conversation_id, run.id
    for stale in (
        replace(owner, owner_token=uuid4()),
        replace(owner, generation=owner.generation + 1),
        replace(owner, worker_instance_id="replacement"),
        replace(owner, contract_version=None),
        replace(owner, tenant=replace(owner.tenant, user_id=uuid4())),
        replace(owner, conversation_id=uuid4()),
    ):
        with run_fence_scope(stale), pytest.raises(RunOwnershipLost):
            await CONVERSATION_STEERS.claim(db, conversation_id=conversation_id, run_id=run_id)
    with run_fence_scope(owner):
        claimed = await CONVERSATION_STEERS.claim(
            db, conversation_id=conversation_id, run_id=run_id
        )
        assert [item.id for item in claimed] == [first.id, second.id]
        await CONVERSATION_STEERS.confirm(
            db, conversation_id=conversation_id, run_id=run_id, steer_ids={first.id, second.id}
        )
        await db.commit()
        assert not await CONVERSATION_STEERS.claim(
            db, conversation_id=conversation_id, run_id=run_id
        )
    for item in (first, second):
        await db.refresh(item)
        assert item.status == "applied"
