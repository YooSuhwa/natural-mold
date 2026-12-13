"""The wait table keeps one active hold per target and the credential rows that wake it."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import (
    ToolConnectionWait,
    ToolConnectionWaitCredential,
)
from app.services.tool_connection_wait_store import credential_ids, set_requirements
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent


def _requirement(credential_id: object = None) -> dict[str, object]:
    return {
        "version": 1,
        "reason": "expired",
        "phase": "admission",
        "required": True,
        "resource": {"type": "mcp_server", "id": str(uuid4()), "name": "Docs"},
        "tool_names": [],
        "fixable_by": "me",
        "connect": {"kind": "oauth", "credential_id": credential_id},
    }


async def _target(db: AsyncSession) -> tuple[Conversation, ConversationRunInput, ConversationRun]:
    conversation = await db.get_one(Conversation, await seed_conversation_with_agent())
    run = ConversationRun(
        conversation_id=conversation.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        status="failed",
        source="chat",
    )
    db.add(run)
    await db.flush()
    pending = ConversationRunInput(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        position=1,
        client_request_id=uuid4().hex,
        source="chat",
        status="pending",
        input_payload={},
    )
    db.add(pending)
    await db.flush()
    return conversation, pending, run


def _wait(conversation: Conversation, **values: object) -> ToolConnectionWait:
    return ToolConnectionWait(
        id=uuid4(),
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        requirements=[],
        **values,
    )


async def _insert(db: AsyncSession, *waits: ToolConnectionWait) -> None:
    async with db.begin_nested():
        db.add_all(waits)
        await db.flush()


async def _links(db: AsyncSession, wait: ToolConnectionWait) -> set[tuple[UUID, UUID]]:
    rows = await db.execute(
        select(
            ToolConnectionWaitCredential.credential_id, ToolConnectionWaitCredential.tenant_id
        ).where(ToolConnectionWaitCredential.wait_id == wait.id)
    )
    return {(credential, tenant) for credential, tenant in rows.tuples()}


async def test_a_new_wait_is_checked_at_once_and_lives_one_day(db: AsyncSession) -> None:
    conversation, pending, _run = await _target(db)
    before = utc_now_naive()
    wait = _wait(conversation, target_kind="input", input_id=pending.id)
    db.add(wait)
    await db.flush()
    after = utc_now_naive()
    assert wait.status == "verifying"
    assert before <= wait.available_at <= after
    day = timedelta(hours=24)
    assert before + day <= wait.expires_at <= after + day
    assert (wait.check_seq, wait.transient_streak, wait.submit_failures) == (0, 0, 0)
    assert (wait.lease_until, wait.lease_token, wait.continuation, wait.last_outcome) == (
        None,
        None,
        None,
        None,
    )


async def test_requirements_keep_one_credential_row_per_named_credential(
    db: AsyncSession,
) -> None:
    conversation, pending, _run = await _target(db)
    wait = _wait(conversation, target_kind="input", input_id=pending.id)
    db.add(wait)
    kept, dropped, added = uuid4(), uuid4(), uuid4()
    await set_requirements(
        db, wait, [_requirement(str(kept)), _requirement(str(dropped)), _requirement(str(kept))]
    )
    await db.flush()
    assert await _links(db, wait) == {(kept, TEST_TENANT_ID), (dropped, TEST_TENANT_ID)}
    await set_requirements(db, wait, [_requirement(str(kept)), _requirement(str(added))])
    await db.flush()
    assert await _links(db, wait) == {(kept, TEST_TENANT_ID), (added, TEST_TENANT_ID)}
    named = [item["connect"]["credential_id"] for item in wait.requirements]
    assert named == [str(kept), str(added)]
    await set_requirements(db, wait, [_requirement(None), _requirement("not-a-uuid")])
    await db.flush()
    assert await _links(db, wait) == set()
    assert len(wait.requirements) == 2


async def test_a_wait_without_an_id_yet_gets_its_links_in_the_same_flush(
    db: AsyncSession,
) -> None:
    conversation, pending, _run = await _target(db)
    wait = ToolConnectionWait(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        target_kind="input",
        input_id=pending.id,
    )
    db.add(wait)
    named = uuid4()
    await set_requirements(db, wait, [_requirement(str(named))])
    await db.flush()
    assert wait.id is not None
    assert await _links(db, wait) == {(named, TEST_TENANT_ID)}


def test_credential_ids_ignore_items_without_a_usable_id() -> None:
    known = uuid4()
    assert credential_ids(
        [
            _requirement(known),
            _requirement(str(known)),
            _requirement(None),
            _requirement(""),
            {"connect": None},
            {},
        ]
    ) == {known}


async def test_each_target_kind_needs_its_own_keys(db: AsyncSession) -> None:
    conversation, pending, run = await _target(db)
    rejected = (
        {"target_kind": "input"},
        {"target_kind": "input", "input_id": pending.id, "source_run_id": run.id},
        {"target_kind": "retry", "input_id": pending.id},
        {"target_kind": "retry", "input_id": pending.id, "source_run_id": run.id, "slots": []},
        {"target_kind": "checkpoint", "source_run_id": run.id},
        {"target_kind": "checkpoint", "source_run_id": run.id, "slots": [], "input_id": pending.id},
        {"target_kind": "goal", "input_id": pending.id},
        {"target_kind": "input", "input_id": pending.id, "status": "paused"},
        {"target_kind": "input", "input_id": pending.id, "status": "released"},
        {"target_kind": "input", "input_id": pending.id, "last_outcome": "lost"},
        {"target_kind": "input", "input_id": pending.id, "continuation": "later"},
        {"target_kind": "input", "input_id": pending.id, "submit_failures": -1},
        {"target_kind": "input", "input_id": pending.id, "check_seq": -1},
        {"target_kind": "input", "input_id": pending.id, "transient_streak": -1},
    )
    for values in rejected:
        with pytest.raises(IntegrityError):
            await _insert(db, _wait(conversation, **values))
    for values in (
        {"target_kind": "input", "input_id": pending.id},
        {"target_kind": "checkpoint", "source_run_id": run.id, "slots": []},
    ):
        await _insert(db, _wait(conversation, **values))


async def test_only_one_active_wait_holds_an_input_or_a_run(db: AsyncSession) -> None:
    conversation, pending, run = await _target(db)
    first = _wait(conversation, target_kind="input", input_id=pending.id)
    held_run = _wait(conversation, target_kind="checkpoint", source_run_id=run.id, slots=[])
    db.add_all([first, held_run])
    await db.flush()
    for values in (
        {"target_kind": "retry", "input_id": pending.id, "source_run_id": run.id},
        {"target_kind": "checkpoint", "source_run_id": run.id, "slots": []},
    ):
        with pytest.raises(IntegrityError):
            await _insert(db, _wait(conversation, status="waiting", **values))
    first.status, first.continuation = "released", "dispatched"
    held_run.status = "expired"
    await db.flush()
    await _insert(
        db,
        _wait(conversation, target_kind="retry", input_id=pending.id, source_run_id=run.id),
        _wait(conversation, target_kind="checkpoint", source_run_id=run.id, slots=[]),
    )
