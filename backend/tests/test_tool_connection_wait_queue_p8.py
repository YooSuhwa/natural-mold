"""A request waiting for its tool connection holds the queue behind it (2-4, D11)."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunAgentInput
from fastapi import Request
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_conversation_agent_id
from app.dependencies import CurrentUser
from app.exceptions import ConflictError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.tool_connection_wait import ToolConnectionWait
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
)
from app.services import (
    ag_ui_commands,
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_service,
)
from app.services.ag_ui_start import accept_start
from app.services.ag_ui_web_gate import check_new_web_post, prepare_web_intake
from app.services.conversation_run_queue_promotion import apply_pending_input, promote_pending_input
from app.services.tool_connection_wait_queue import WAITING_CODE, is_held
from app.services.tool_connection_waits import cancel_wait, request_checks
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.feature_setting_helpers import company_default_on
from tests.integration._seed import seed_conversation_with_agent

pytestmark = pytest.mark.asyncio

OWNER = unit_context(TEST_USER_ID)


async def _enqueue(
    db: AsyncSession, conversation_id: UUID, name: str, *, priority: int = 0
) -> ConversationRunInput:
    queued = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=name,
        source="chat",
        input_payload={"messages": [{"role": "user", "content": name}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=priority,
    )
    await db.commit()
    return queued


async def _goal_followup(db: AsyncSession, conversation_id: UUID) -> ConversationRunInput:
    conversation = await db.get_one(Conversation, conversation_id)
    position = await db.scalar(
        select(func.max(ConversationRunInput.position)).where(
            ConversationRunInput.conversation_id == conversation_id
        )
    )
    row = ConversationRunInput(
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        client_request_id=f"goal-{uuid4()}",
        source="goal_followup",
        status="pending",
        priority=0,
        position=(position or 0) + 1,
        input_payload={"messages": [{"role": "user", "content": "continue the goal"}]},
    )
    db.add(row)
    await db.commit()
    return row


async def _hold(
    db: AsyncSession,
    queued: ConversationRunInput,
    *,
    kind: str = "input",
    status: str = "waiting",
    source_run_id: UUID | None = None,
) -> ToolConnectionWait:
    conversation = await db.get_one(Conversation, queued.conversation_id)
    wait = ToolConnectionWait(
        id=uuid4(),
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        target_kind=kind,
        input_id=queued.id,
        source_run_id=source_run_id,
        requirements=[],
        status=status,
    )
    db.add(wait)
    await db.commit()
    return wait


async def _release(db: AsyncSession, wait: ToolConnectionWait) -> None:
    wait.status, wait.continuation = "released", "dispatched"
    await db.commit()


async def _next(db: AsyncSession, conversation_id: UUID) -> UUID | None:
    """Claim the next input and finish its run, as the worker would."""
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    if claimed is None:
        await db.commit()
        return None
    await conversation_run_service.transition_run(db, claimed.run, "failed")
    await db.commit()
    return claimed.input.id


async def _running(db: AsyncSession, conversation_id: UUID) -> ConversationRun:
    conversation = await db.get_one(Conversation, conversation_id)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=OWNER,
        source="chat",
        input_preview="busy",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="w")
    await db.commit()
    return run


async def test_new_questions_and_goal_followups_wait_behind_an_interrupt_goes_first(
    db: AsyncSession,
) -> None:
    """2-A4."""
    conversation_id = await seed_conversation_with_agent()
    held = await _enqueue(db, conversation_id, "needs a connection")
    wait = await _hold(db, held)
    question = await _enqueue(db, conversation_id, "new question")
    goal = await _goal_followup(db, conversation_id)

    assert await _next(db, conversation_id) is None
    assert [await is_held(db, item.id) for item in (held, question, goal)] == [True] * 3

    interrupt = await _enqueue(db, conversation_id, "stop and do this", priority=100)
    assert not await is_held(db, interrupt.id)
    assert await _next(db, conversation_id) == interrupt.id
    assert await _next(db, conversation_id) is None

    canceled = await cancel_wait(
        db, context=OWNER, conversation_id=conversation_id, wait_id=wait.id
    )
    await db.commit()
    assert canceled.ended and canceled.executable
    await db.refresh(held)
    assert held.status == "canceled"
    assert not await is_held(db, goal.id)
    assert await _next(db, conversation_id) == question.id


async def test_two_held_inputs_run_front_first_whichever_connects_first(
    db: AsyncSession,
) -> None:
    """2-A4b."""
    conversation_id = await seed_conversation_with_agent()
    front = await _enqueue(db, conversation_id, "front")
    back = await _enqueue(db, conversation_id, "back")
    front_wait = await _hold(db, front)
    back_wait = await _hold(db, back)

    await _release(db, back_wait)
    assert await _next(db, conversation_id) is None
    await _release(db, front_wait)
    assert await _next(db, conversation_id) == front.id
    assert await _next(db, conversation_id) == back.id


async def test_the_front_input_runs_while_a_later_one_still_waits(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    front = await _enqueue(db, conversation_id, "front")
    back = await _enqueue(db, conversation_id, "back")
    front_wait = await _hold(db, front)
    await _hold(db, back)

    await _release(db, front_wait)
    assert await _next(db, conversation_id) == front.id
    assert await _next(db, conversation_id) is None


async def test_a_reorder_moves_the_basis(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    held = await _enqueue(db, conversation_id, "held")
    later = await _enqueue(db, conversation_id, "later")
    await _hold(db, held)
    assert await _next(db, conversation_id) is None

    await conversation_run_queue_service.reorder_pending_inputs(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        ordered_input_ids=[later.id, held.id],
        expected_revisions={later.id: later.revision, held.id: held.revision},
    )
    await db.commit()
    assert await _next(db, conversation_id) == later.id
    assert await _next(db, conversation_id) is None


async def test_a_retry_wait_holds_from_the_failed_inputs_place(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    failed = await _enqueue(db, conversation_id, "failed first")
    later = await _enqueue(db, conversation_id, "later")
    run = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert run is not None and run.input.id == failed.id
    await conversation_run_service.transition_run(db, run.run, "failed")
    run.input.status = "failed"
    await db.commit()
    await _hold(db, failed, kind="retry", source_run_id=run.run.id)

    assert await _next(db, conversation_id) is None
    assert await is_held(db, later.id)


async def test_a_retry_wait_keeps_holding_while_its_retry_is_submitted(
    db: AsyncSession,
) -> None:
    """A continuing wait is still active: the queue stays behind it until it is released."""
    conversation_id = await seed_conversation_with_agent()
    failed = await _enqueue(db, conversation_id, "failed first")
    later = await _enqueue(db, conversation_id, "later")
    run = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert run is not None and run.input.id == failed.id
    await conversation_run_service.transition_run(db, run.run, "failed")
    run.input.status = "failed"
    await db.commit()
    wait = await _hold(db, failed, kind="retry", status="continuing", source_run_id=run.run.id)

    assert await _next(db, conversation_id) is None
    wait.status, wait.continuation = "released", "retry_submitted"
    await db.commit()
    assert await _next(db, conversation_id) == later.id


async def test_an_input_wait_holds_nothing_once_its_input_left_the_queue(
    db: AsyncSession,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    held = await _enqueue(db, conversation_id, "needs a connection")
    later = await _enqueue(db, conversation_id, "later")
    await _hold(db, held)
    held.status = "canceled"
    await db.commit()

    assert await _next(db, conversation_id) == later.id


async def test_user_inputs_run_ahead_of_a_waiting_goal_followup(db: AsyncSession) -> None:
    """Goal followups are claimed last, so a goal followup basis holds no user input."""
    conversation_id = await seed_conversation_with_agent()
    goal = await _goal_followup(db, conversation_id)
    await _hold(db, goal)
    question = await _enqueue(db, conversation_id, "new question")

    assert not await is_held(db, question.id)
    assert await _next(db, conversation_id) == question.id
    assert await _next(db, conversation_id) is None


async def test_queue_recovery_leaves_a_held_conversation_alone(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A17b: no dispatch (so no lock attempt) for a conversation whose inputs all wait."""
    held_conversation = await seed_conversation_with_agent()
    free_conversation = await seed_conversation_with_agent()
    held = await _enqueue(db, held_conversation, "held")
    await _hold(db, held)
    await _hold(db, await _enqueue(db, held_conversation, "held too"))
    await _enqueue(db, held_conversation, "behind them")
    await _enqueue(db, free_conversation, "free")
    dispatched: list[UUID] = []

    async def spy(conversation_id: UUID) -> None:
        dispatched.append(conversation_id)

    monkeypatch.setattr(conversation_run_queue_worker, "dispatch_next_for_conversation", spy)

    for _ in range(3):
        await conversation_run_queue_worker.recover_conversation_queue()

    assert dispatched == [free_conversation] * 3


async def _wire(conversation_id: UUID, run_id: str) -> RunAgentInput:
    return RunAgentInput.model_validate(
        {
            "threadId": str(conversation_id),
            "runId": run_id,
            "messages": [{"id": f"local-{run_id}", "role": "user", "content": "now"}],
            "forwardedProps": {"moldy": {"strategy": "interrupt"}},
        }
    )


async def _interrupt(db: AsyncSession, conversation_id: UUID, request: Request) -> UUID:
    wire = await _wire(conversation_id, f"interrupt-{uuid4()}")
    digest = hashlib.sha256(wire.model_dump_json(by_alias=True).encode()).hexdigest()
    conversation = await db.get_one(Conversation, conversation_id)
    intake, replay_only = await prepare_web_intake(db, OWNER, conversation, wire)
    assert intake is not None and not replay_only
    checked = await check_new_web_post(db, intake, OWNER, wire)
    held = await ag_ui_commands.find_or_reserve(db, OWNER, conversation_id, wire.run_id, digest)
    binding = await accept_start(
        db=db,
        context=OWNER,
        user=CurrentUser(id=TEST_USER_ID, name="Test", email="test@test.com"),
        conversation=conversation,
        request=request,
        run_input=wire,
        intake=intake,
        checked=checked,
        admission=held,
    )
    await db.commit()
    assert binding.input_id is not None
    return binding.input_id


async def test_an_interrupt_behind_a_waiting_interrupt_leaves_the_run_alone(
    db: AsyncSession,
) -> None:
    """2-A24."""
    conversation_id = await seed_conversation_with_agent()
    run = await _running(db, conversation_id)
    waiting = await _enqueue(db, conversation_id, "waiting interrupt", priority=100)
    await _hold(db, waiting)
    request = Request({"type": "http", "headers": []})

    later = await _interrupt(db, conversation_id, request)

    await db.refresh(run)
    assert (run.status, run.cancel_requested_at) == ("running", None)
    assert getattr(request.state, "ag_ui_predecessor_id", None) is None
    assert await is_held(db, later)


async def test_an_interrupt_ahead_of_the_basis_still_interrupts(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    run = await _running(db, conversation_id)
    await _hold(db, await _enqueue(db, conversation_id, "ordinary waiting input"))
    request = Request({"type": "http", "headers": []})

    ahead = await _interrupt(db, conversation_id, request)

    await db.refresh(run)
    assert (run.status, run.cancel_reason) == ("canceling", "steer")
    assert request.state.ag_ui_predecessor_id == run.id
    assert not await is_held(db, ahead)


async def test_a_waiting_input_cannot_be_promoted_or_applied_now(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A17."""
    company_default_on(monkeypatch)
    conversation_id = await seed_conversation_with_agent()
    run = await _running(db, conversation_id)
    held = await _enqueue(db, conversation_id, "held")
    await _hold(db, held)
    held_id, revision, run_id = held.id, held.revision, run.id

    with pytest.raises(ConflictError) as promoted:
        await promote_pending_input(
            db,
            conversation_id=conversation_id,
            input_id=held_id,
            context=OWNER,
            expected_revision=revision,
        )
    await db.rollback()
    with pytest.raises(ConflictError) as applied:
        await apply_pending_input(
            db,
            conversation_id=conversation_id,
            input_id=held_id,
            context=OWNER,
            expected_revision=revision,
            run_id=run_id,
        )
    await db.rollback()

    assert promoted.value.code == applied.value.code == WAITING_CODE
    assert promoted.value.status == 409
    await db.refresh(run)
    await db.refresh(held)
    assert (run.status, run.cancel_requested_at) == ("running", None)
    assert (held.status, held.priority, held.revision) == ("pending", 0, 1)


async def test_promoting_an_input_behind_a_waiting_interrupt_leaves_the_run_alone(
    db: AsyncSession,
) -> None:
    """2-4: a promoted input that still waits behind the basis does not stop the run."""
    conversation_id = await seed_conversation_with_agent()
    run = await _running(db, conversation_id)
    waiting = await _enqueue(db, conversation_id, "waiting interrupt", priority=100)
    await _hold(db, waiting)
    behind = await _enqueue(db, conversation_id, "behind")
    behind_id, revision = behind.id, behind.revision

    promoted = await promote_pending_input(
        db,
        conversation_id=conversation_id,
        input_id=behind_id,
        context=OWNER,
        expected_revision=revision,
    )
    await db.commit()

    assert promoted.predecessor_run_id is None
    await db.refresh(run)
    await db.refresh(behind)
    assert (run.status, run.cancel_requested_at) == ("running", None)
    assert (behind.priority, behind.revision) == (100, revision + 1)
    assert await is_held(db, behind_id)


async def test_canceling_a_waiting_input_cancels_its_wait_and_runs_nothing(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A5: the input cancel API ends the wait; a late sign-in finds nothing to do."""
    conversation_id = await seed_conversation_with_agent()
    held = await _enqueue(db, conversation_id, "held")
    wait = await _hold(db, held)

    response = await client.delete(
        f"/api/conversations/{conversation_id}/run-inputs/{held.id}",
        params={"expected_revision": held.revision},
    )

    assert response.status_code == 200
    assert response.json()["connection_wait"] is None
    await db.refresh(wait)
    await db.refresh(held)
    assert (wait.status, held.status) == ("canceled", "canceled")
    assert await request_checks(db, {wait.id}) == []
    await db.commit()
    await db.refresh(wait)
    assert (wait.status, wait.check_seq) == ("canceled", 0)
    assert await _next(db, conversation_id) is None


async def test_the_queue_list_marks_the_waiting_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id = await seed_conversation_with_agent()
    held = await _enqueue(db, conversation_id, "held")
    behind = await _enqueue(db, conversation_id, "behind")
    wait = await _hold(db, held)

    response = await client.get(f"/api/conversations/{conversation_id}/run-inputs")

    assert response.status_code == 200
    items: dict[str, Any] = {item["id"]: item for item in response.json()["items"]}
    assert items[str(held.id)]["connection_wait"] == {"wait_id": str(wait.id), "status": "waiting"}
    assert items[str(behind.id)]["connection_wait"] is None


async def test_a_protected_queue_list_still_marks_the_waiting_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    """The hold applies there too, so the list must tell the page to hide the buttons."""
    conversation_id = await seed_conversation_with_agent()
    held = await _enqueue(db, conversation_id, "held")
    wait = await _hold(db, held)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", on_detection="redact", prohibit_original=True
        ).model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()

    response = await client.get(f"/api/conversations/{conversation_id}/run-inputs")

    assert response.status_code == 200, response.text
    [item] = response.json()["items"]
    assert item["connection_wait"] == {"wait_id": str(wait.id), "status": "waiting"}
