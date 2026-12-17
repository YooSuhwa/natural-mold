"""A queued chat input that fails at the worker for its connection waits for the server's
retry (2-3), and a retry the user presses ends that wait (2-5, 2-A20h).

The run worker launches the claimed input and fails it for the agent's required tool
the caller has not connected (the stage-1 path, P4); the same transition opens the
``retry`` wait. Tool resolution, the queue, the check job and the server submission are
real; the queue wake-ups after a commit are spies, so each test claims explicitly.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.config import settings
from app.conversation_runs.commands import COMMAND_SOURCES
from app.conversation_runs.sources import CONVERSATION_MESSAGE, SUBAGENT_RESULT
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.dependencies import CurrentUser
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import (
    ag_ui_server_submission,
    ag_ui_submission,
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_service,
    tool_connection_wait_open,
)
from app.services import conversation_goal_worker as goal_worker
from app.services import tool_connection_wait_cleanup as cleanup
from app.services import tool_connection_wait_worker as worker
from app.services import tool_connection_waits as wait_service
from app.services.conversation_goal_worker import GOAL_INPUT_SOURCE
from app.services.conversation_run_queue_launch import _fail_claimed_input
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.test_connection_card_queue_p4 import (  # noqa: F401
    _launch_by_worker,
    _queued_chat,
    _required_tool,
    _stored,
    executed,
)
from tests.test_conversation_goal_worker import _accept as _accept_goal_turn
from tests.test_conversation_goal_worker import _seed as _seed_goal
from tests.test_tool_connection_wait_api_p8 import _snapshot_waits
from tests.test_tool_connection_wait_api_p8 import _wait as _api_wait
from tests.test_tool_connection_wait_check_p9 import _bind, _credential, _input, _reload
from tests.test_tool_connection_wait_outcomes_p9 import (  # noqa: F401
    _oauth_server,
    _owner,
    _provider_down,
    notices,
)
from tests.test_tool_connection_wait_submission_p10 import _publish_web_policy

pytestmark = pytest.mark.asyncio

OWNER = unit_context(TEST_USER_ID)
USER = CurrentUser(id=TEST_USER_ID, name="Test", email="test@test.com")


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    """The wait flag on; the check job leads; its queue wake-ups are recorded."""
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)
    calls: list[UUID] = []

    async def healthy() -> bool:
        return True

    async def spy(conversation_id: UUID) -> None:
        calls.append(conversation_id)

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", healthy)
    monkeypatch.setattr(job, "_last_tenant", None)
    monkeypatch.setattr(worker, "dispatch_next_for_conversation", spy)
    monkeypatch.setattr(ag_ui_server_submission, "dispatch_next_for_conversation", spy)
    return calls


async def _waits(db: AsyncSession, conversation_id: UUID) -> list[ToolConnectionWait]:
    return list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(ToolConnectionWait.conversation_id == conversation_id)
            .order_by(ToolConnectionWait.created_at)
            .execution_options(populate_existing=True)
        )
    )


async def _inputs(db: AsyncSession, conversation_id: UUID) -> list[ConversationRunInput]:
    return list(
        await db.scalars(
            select(ConversationRunInput)
            .where(ConversationRunInput.conversation_id == conversation_id)
            .order_by(ConversationRunInput.created_at)
            .execution_options(populate_existing=True)
        )
    )


async def _claim(db: AsyncSession, conversation_id: UUID) -> ConversationRunInput | None:
    """Claim the next input and finish its run, so the one after can be claimed."""
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    if claimed is None:
        await db.commit()
        return None
    await conversation_run_service.transition_run(
        db, claimed.run, "running", worker_instance_id="this-process"
    )
    await conversation_run_service.transition_run(db, claimed.run, "completed")
    await db.commit()
    return claimed.input


async def _connect(db: AsyncSession, tool: Tool) -> None:
    await _bind(db, tool, await _credential(db))


async def _disconnect(db: AsyncSession, tool: Tool) -> None:
    await db.execute(
        delete(ResourceCredentialBinding).where(ResourceCredentialBinding.resource_id == tool.id)
    )
    await db.commit()


async def _failed_with_a_wait(
    db: AsyncSession,
) -> tuple[UUID, Tool, ConversationRunInput, UUID, ToolConnectionWait]:
    conversation_id, tool = await _queued_chat(db)
    run_id = await _launch_by_worker(conversation_id)
    _, failed = await _stored(run_id)
    [wait] = await _waits(db, conversation_id)
    return conversation_id, tool, failed, run_id, wait


async def test_a_queued_chat_failing_for_its_connection_waits_and_is_retried_in_its_place(
    db: AsyncSession, waits: list[UUID]
) -> None:
    """2-3, 2-A9: the failed input's retry wait is opened in the failing transaction and
    holds the two inputs behind it; once connected the server retries the input once at
    its own priority and position, then the two run in order."""
    conversation_id, tool = await _queued_chat(db)
    second = await _input(db, conversation_id)
    third = await _input(db, conversation_id)
    started = utc_now_naive()

    run_id = await _launch_by_worker(conversation_id)

    run, failed = await _stored(run_id)
    assert (run.status, run.error_code, failed.status) == (
        "failed",
        "credential_binding_required",
        "failed",
    )
    [wait] = await _waits(db, conversation_id)
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "retry",
        "verifying",
        failed.id,
        run_id,
    )
    assert (wait.user_id, wait.org_id, wait.tenant_id) == (
        TEST_USER_ID,
        TEST_ORG_ID,
        TEST_TENANT_ID,
    )
    assert started - timedelta(seconds=1) <= wait.available_at <= utc_now_naive()
    assert wait.requirements == (run.metadata_json or {})[requirements.CONNECTION_KEY]
    assert (
        await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id) is None
    )
    assert {row.id: row.status for row in await _inputs(db, conversation_id)} == {
        failed.id: "failed",
        second.id: "pending",
        third.id: "pending",
    }

    await _connect(db, tool)
    await job.check_due_tool_connection_waits()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    assert waits == [conversation_id]
    retry = await db.get_one(ConversationRunInput, done.continuation_input_id)
    assert retry.client_request_id == f"agui-retry:{failed.id.hex}"
    assert (retry.priority, retry.position) == (failed.priority, failed.position)
    order = [await _claim(db, conversation_id) for _ in range(4)]
    assert [row.id if row else None for row in order] == [retry.id, second.id, third.id, None]
    assert len(await _inputs(db, conversation_id)) == 4


def _metrics(caplog: pytest.LogCaptureFixture, wait_id: UUID) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("metric=tool_connection_wait_")
        and f"wait_id={wait_id}" in record.getMessage()
    ]


async def test_a_retry_wait_logs_its_opening_checks_and_ending_for_the_rollout(
    db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Rollout 관찰 지표: the wait's creation with the reason of each requirement, every
    check's result, and how it ended with how long it held the queue are logged, and no
    log line carries the question."""
    conversation_id, tool = await _queued_chat(db)
    caplog.set_level(logging.INFO)

    await _launch_by_worker(conversation_id)
    [wait] = await _waits(db, conversation_id)
    wait_id = wait.id
    reasons = ",".join(sorted(str(item["reason"]) for item in wait.requirements))
    await job.check_due_tool_connection_waits()
    await _connect(db, tool)
    await wait_service.request_checks(db, [wait_id])
    await db.commit()
    await job.check_due_tool_connection_waits()

    assert (await _reload(db, wait)).continuation == "retry_submitted"
    lines = _metrics(caplog, wait_id)
    assert lines[:3] == [
        f"metric=tool_connection_wait_opened wait_id={wait_id} kind=retry reasons={reasons}",
        f"metric=tool_connection_wait_checked wait_id={wait_id} kind=retry outcome=unresolved",
        f"metric=tool_connection_wait_checked wait_id={wait_id} kind=retry outcome=resolved",
    ]
    [ended] = lines[3:]
    assert ended.startswith(
        f"metric=tool_connection_wait_ended wait_id={wait_id} kind=retry status=released "
        "continuation=retry_submitted held_s="
    )
    assert all("고객 정보" not in record.getMessage() for record in caplog.records)


async def test_a_reorder_behind_a_retry_wait_keeps_the_later_inputs_behind_the_failed_one(
    db: AsyncSession, waits: list[UUID]
) -> None:
    """2-4, D11, 2-A9: a reorder moves only the inputs behind the failed one. Later in a
    conversation the failed input's position is past 1; the inputs behind it stay held
    while its wait is active, and once connected the server's retry runs first, then the
    inputs in their new order."""
    conversation_id, tool = await _queued_chat(db)
    assert await _claim(db, conversation_id) is not None
    first = await _input(db, conversation_id)
    second = await _input(db, conversation_id)
    third = await _input(db, conversation_id)
    first_id, second_id, third_id = first.id, second.id, third.id
    _, failed = await _stored(await _launch_by_worker(conversation_id))
    assert (failed.id, failed.status, failed.position) == (first_id, "failed", 2)
    [wait] = await _waits(db, conversation_id)
    revisions = {row.id: row.revision for row in await _inputs(db, conversation_id)}

    await conversation_run_queue_service.reorder_pending_inputs(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        ordered_input_ids=[third_id, second_id],
        expected_revisions={third_id: revisions[third_id], second_id: revisions[second_id]},
    )
    await db.commit()

    assert (
        await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id) is None
    )
    assert {row.id: row.status for row in await _inputs(db, conversation_id)}[third_id] == (
        "pending"
    )
    await _connect(db, tool)
    await job.check_due_tool_connection_waits()
    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    order = [await _claim(db, conversation_id) for _ in range(4)]
    assert [row.id if row else None for row in order] == [
        done.continuation_input_id,
        third_id,
        second_id,
        None,
    ]


async def test_an_input_the_rollback_command_released_fails_into_the_stage_one_card(
    db: AsyncSession, waits: list[UUID]
) -> None:
    """2-A23, rollout: the rollback command runs while a process still has the wait flag
    on. The waiting input it released runs and fails for the same connection; its run
    shows the stage 1 card, no new wait is opened for it and the snapshot lists none."""
    conversation_id, _ = await _queued_chat(db)
    [queued] = await _inputs(db, conversation_id)
    queued_id = queued.id
    await _api_wait(db, conversation_id, input_id=queued_id, status="waiting")

    assert await cleanup.release_all_waits() == 1
    run, failed = await _stored(await _launch_by_worker(conversation_id))

    assert (failed.id, failed.status) == (queued_id, "failed")
    assert (run.status, run.error_code) == ("failed", "credential_binding_required")
    assert (run.metadata_json or {})[requirements.CONNECTION_KEY]
    ended = [(wait.status, wait.continuation) for wait in await _waits(db, conversation_id)]
    assert ended == [("released", "rolled_back")]
    assert await _snapshot_waits(conversation_id) == []


async def test_a_server_retry_that_fails_again_waits_again_and_keeps_the_queue_held(
    db: AsyncSession, waits: list[UUID]
) -> None:
    """2-A29: the server's retry input carries the retry request id too; as the
    continuation of a wait it is not a retry the user pressed, so it waits again."""
    conversation_id, tool, failed, _, first = await _failed_with_a_wait(db)
    later = await _input(db, conversation_id)
    await _connect(db, tool)
    await job.check_due_tool_connection_waits()
    released = await _reload(db, first)
    assert (released.status, released.continuation) == ("released", "retry_submitted")
    retry_id = released.continuation_input_id
    assert retry_id is not None
    await _disconnect(db, tool)

    rerun_id = await _launch_by_worker(conversation_id)

    rerun, retried = await _stored(rerun_id)
    assert (retried.id, retried.status, rerun.status) == (retry_id, "failed", "failed")
    again = [wait for wait in await _waits(db, conversation_id) if wait.id != first.id]
    assert [
        (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) for wait in again
    ] == [("retry", "verifying", retry_id, rerun_id)]
    assert (
        await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id) is None
    )
    assert (await db.get_one(ConversationRunInput, later.id, populate_existing=True)).status == (
        "pending"
    )
    assert failed.id != retry_id


async def test_a_retry_the_user_pressed_that_fails_at_the_worker_does_not_wait(
    db: AsyncSession,
) -> None:
    """2-A17c: the user's own retry (the retry request id, continuing no wait) fails with
    the stage-1 card only, and the queue behind it moves on."""
    conversation_id, _ = await _queued_chat(db)
    failed = (await _inputs(db, conversation_id))[0]
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed is not None and claimed.input.id == failed.id
    await conversation_run_service.transition_run(db, claimed.run, "failed")
    claimed.input.status = "failed"
    await db.commit()
    pressed = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=f"agui-retry:{failed.id.hex}",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "고객 정보 찾아줘"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    later = await _input(db, conversation_id)

    run_id = await _launch_by_worker(conversation_id)

    run, retried = await _stored(run_id)
    assert (retried.id, run.error_code) == (pressed.id, "credential_binding_required")
    assert requirements.CONNECTION_KEY in (run.metadata_json or {})
    assert await _waits(db, conversation_id) == []
    claimed_later = await _claim(db, conversation_id)
    assert claimed_later is not None and claimed_later.id == later.id


async def test_a_goal_followup_failing_for_its_connection_does_not_wait(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A16: the goal's automatic followup fails at the worker with the stage-1 card only,
    and a chat input sent after it is claimed as usual."""
    conversation, _ = await _seed_goal(db, monkeypatch)
    conversation_id = conversation.id
    first = await _accept_goal_turn(db, conversation)
    await conversation_run_service.transition_run(
        db, first, "running", worker_instance_id="this-process"
    )
    await conversation_run_service.transition_run(db, first, "completed")
    await db.commit()
    await goal_worker.reconcile_goal_run(db, first.id, conversation_id)
    await db.commit()
    await _required_tool(db, conversation_id)
    [followup] = await _inputs(db, conversation_id)
    assert (followup.source, followup.status) == (GOAL_INPUT_SOURCE, "pending")

    run_id = await _launch_by_worker(conversation_id)

    run, failed = await _stored(run_id)
    assert (failed.id, failed.status, run.error_code) == (
        followup.id,
        "failed",
        "credential_binding_required",
    )
    assert requirements.CONNECTION_KEY in (run.metadata_json or {})
    assert await _waits(db, conversation_id) == []
    later = await _input(db, conversation_id)
    claimed_later = await _claim(db, conversation_id)
    assert claimed_later is not None and claimed_later.id == later.id


async def _claimed_chat(
    db: AsyncSession,
) -> tuple[UUID, UUID, ConversationRunInput, ConversationRun]:
    """A queued chat input claimed by the queue, its run queued, and the agent's
    unconnected required tool."""
    conversation_id, tool = await _queued_chat(db)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed is not None
    await db.commit()
    return conversation_id, tool.id, claimed.input, claimed.run


async def _fail(queued: ConversationRunInput, run: ConversationRun, tool_id: UUID) -> None:
    item = requirements.requirement(
        reason="missing",
        resource_type="tool",
        resource_id=tool_id,
        resource_name="crm_lookup",
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="binding",
        tool_names=["crm_lookup"],
    )
    await _fail_claimed_input(
        queued.id,
        error_code="credential_binding_required",
        expected_run_id=run.id,
        connection=[item],
        org_context=OWNER,
    )


async def _status(db: AsyncSession, input_id: UUID) -> str:
    return (await db.get_one(ConversationRunInput, input_id, populate_existing=True)).status


@pytest.mark.parametrize(
    "source",
    [
        GOAL_INPUT_SOURCE,
        "steer",
        SUBAGENT_RESULT,
        CONVERSATION_MESSAGE,
        *COMMAND_SOURCES,
    ],
)
async def test_inputs_that_are_not_a_chat_turn_fail_without_a_wait(
    db: AsyncSession, source: str
) -> None:
    """2-A16, 2-A17c: goal followups, steers rolled over to the queue, agent inputs and run
    commands (resume, edit, regenerate) fail at the worker with the stage-1 card only (no
    retry as a new chat turn exists for them), and the input behind them is claimed as
    usual."""
    conversation_id, tool_id, queued, run = await _claimed_chat(db)
    later = await _input(db, conversation_id)
    queued.source = source
    await db.commit()
    queued_id = queued.id

    await _fail(queued, run, tool_id)

    assert await _status(db, queued_id) == "failed"
    assert await _waits(db, conversation_id) == []
    claimed_later = await _claim(db, conversation_id)
    assert claimed_later is not None and claimed_later.id == later.id


async def test_a_failure_after_the_conversation_became_protected_does_not_wait(
    db: AsyncSession,
) -> None:
    """2-A17c: the company published its enforcing web input policy after the input was
    claimed; its connection failure keeps the stage-1 card only."""
    conversation_id, tool_id, queued, run = await _claimed_chat(db)
    queued_id = queued.id
    await _publish_web_policy(db)

    await _fail(queued, run, tool_id)

    assert await _status(db, queued_id) == "failed"
    assert await _waits(db, conversation_id) == []


async def test_a_transient_connection_problem_at_the_worker_fails_without_a_wait(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-3: the provider is down when the worker refreshes the required MCP server's token.
    The run keeps the transient requirement for the card (1-3, 1-5), nothing waits (only
    missing, expired or owner_repair reasons do), and the input behind it is claimed as
    usual."""
    _provider_down(monkeypatch)
    conversation_id = await seed_conversation_with_agent()
    await _oauth_server(db, conversation_id)
    first = await _input(db, conversation_id)
    later = await _input(db, conversation_id)

    run_id = await _launch_by_worker(conversation_id)

    run, failed = await _stored(run_id)
    assert (failed.id, failed.status, run.error_code) == (
        first.id,
        "failed",
        "CREDENTIAL_TEMPORARILY_UNAVAILABLE",
    )
    stored = (run.metadata_json or {})[requirements.CONNECTION_KEY]
    assert [item["reason"] for item in stored] == ["transient"]
    assert await _waits(db, conversation_id) == []
    claimed_later = await _claim(db, conversation_id)
    assert claimed_later is not None and claimed_later.id == later.id


async def test_a_protected_queued_chat_fails_without_a_wait(db: AsyncSession) -> None:
    """2-A17c: the input admitted by the protection gate fails with the plain failure, as
    in stage 1, and nothing waits."""
    conversation_id, _ = await _queued_chat(db, protected=True)

    run_id = await _launch_by_worker(conversation_id)

    run, failed = await _stored(run_id)
    assert (run.error_code, failed.status) == ("queue_rehydrate_failed", "failed")
    assert await _waits(db, conversation_id) == []


async def test_with_the_wait_flag_off_a_failure_keeps_the_card_only(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rollout: the stage-1 card without a wait."""
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    conversation_id, tool = await _queued_chat(db)

    run_id = await _launch_by_worker(conversation_id)

    run, _ = await _stored(run_id)
    assert requirements.resources_of((run.metadata_json or {})[requirements.CONNECTION_KEY]) == {
        ("tool", str(tool.id))
    }
    assert await _waits(db, conversation_id) == []


async def test_an_owner_repair_failure_tells_the_owner_after_the_wait_is_saved(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    notices: list[set[str]],  # noqa: F811
) -> None:
    """2-6 (worker stage): the retry wait for the owner's unusable shared account tells the
    owner once after the failing transaction commits."""
    conversation_id, tool = await _queued_chat(db)
    owner = await _owner(db)
    shared = await _credential(db, user_id=owner, status="disabled")
    tool_id, tool_name, shared_id = tool.id, tool.name, shared.id
    original = run_resolution.RunCredentialResolver.credential_for

    async def owners_account(self: Any, row: Any, kind: str, **kwargs: Any) -> Any:
        if row.id != tool_id:
            return await original(self, row, kind, **kwargs)
        raise run_resolution.subject_mismatch(
            reason="shared_unusable",
            connection=requirements.from_subject_mismatch(
                resource_type="tool",
                resource_id=tool_id,
                resource_name=tool_name,
                credential_id=shared_id,
                credential_user_id=owner,
                definition_key="http_bearer",
                requester_user_id=TEST_USER_ID,
            ),
        )

    monkeypatch.setattr(run_resolution.RunCredentialResolver, "credential_for", owners_account)

    await _launch_by_worker(conversation_id)

    [wait] = await _waits(db, conversation_id)
    assert wait.target_kind == "retry"
    assert [(item["reason"], item["connect"]["owner_notified"]) for item in wait.requirements] == [
        ("owner_repair", True)
    ]
    assert notices == [{str(shared_id)}]


async def _press_retry(client: AsyncClient, conversation_id: UUID, input_id: UUID) -> Any:
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    return await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json={
            "threadId": str(conversation_id),
            "runId": "sdkretrypressed",
            "protocolVersion": "1.0",
            "messages": [],
            "forwardedProps": {"moldy": {"operation": "retry", "retryInputId": str(input_id)}},
        },
        headers={
            "Accept": "application/vnd.moldy.run-receipt+json",
            "X-Moldy-Connection-Wait": "1",
        },
    )


async def test_a_retry_the_user_presses_ends_the_retry_wait_and_is_not_held_by_it(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A20h, D11: the user's retry from the failed bubble supersedes the active retry wait
    of the same failed run in its acceptance and takes the failed input's place, so its own
    route claims it right away, before the two inputs the wait held; they follow in order."""
    conversation_id, tool = await _queued_chat(db)
    second = await _input(db, conversation_id)
    third = await _input(db, conversation_id)
    _, failed = await _stored(await _launch_by_worker(conversation_id))
    [wait] = await _waits(db, conversation_id)
    await _connect(db, tool)

    pressed = await _press_retry(client, conversation_id, failed.id)

    assert pressed.status_code == 200, pressed.text
    assert "connectionWait" not in pressed.json()
    assert (await _reload(db, wait)).status == "superseded"
    retried = await db.get_one(
        ConversationRunInput, UUID(pressed.json()["inputId"]), populate_existing=True
    )
    assert (retried.client_request_id, retried.status) == (f"agui-retry:{failed.id.hex}", "claimed")
    assert (retried.priority, retried.position) == (failed.priority, failed.position)
    assert retried.run_id is not None
    assert {row.id: row.status for row in await _inputs(db, conversation_id)} == {
        failed.id: "failed",
        second.id: "pending",
        third.id: "pending",
        retried.id: "claimed",
    }
    run = await db.get_one(ConversationRun, retried.run_id, populate_existing=True)
    await conversation_run_service.transition_run(
        db, run, "running", worker_instance_id="this-process"
    )
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()
    order = [await _claim(db, conversation_id) for _ in range(3)]
    assert [row.id if row else None for row in order] == [second.id, third.id, None]


async def _gate_refusals(db: AsyncSession, conversation_id: UUID) -> list[str | None]:
    return list(
        await db.scalars(
            select(AuditEvent.reason_code).where(
                AuditEvent.action == "conversation_gate.decision",
                AuditEvent.target_id == str(conversation_id),
            )
        )
    )


async def _gate_sent_and_failed(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> tuple[UUID, ConversationRunInput, ToolConnectionWait]:
    """A chat sent over the AG-UI route while the company's web input policy is off (so it
    is pinned off) fails at the worker for its connection and opens its retry wait; the
    tool is connected again."""
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(ag_ui_submission, "wake_queued_start", AsyncMock())
    conversation_id = await seed_conversation_with_agent()
    tool = await _required_tool(db, conversation_id)
    await _connect(db, tool)
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    sent = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json={
            "threadId": str(conversation_id),
            "runId": "sdkfirstsend",
            "protocolVersion": "1.0",
            "messages": [{"id": "user1", "role": "user", "content": "find the customer"}],
        },
        headers={"Accept": "application/vnd.moldy.run-receipt+json"},
    )
    assert sent.status_code == 200, sent.text
    await _disconnect(db, tool)
    _, failed = await _stored(await _launch_by_worker(conversation_id))
    [wait] = await _waits(db, conversation_id)
    assert (wait.target_kind, wait.status, wait.input_id) == ("retry", "verifying", failed.id)
    await _connect(db, tool)
    return conversation_id, failed, wait


async def test_a_retry_the_user_presses_after_the_conversation_became_protected_ends_the_wait(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A20h on a conversation that became protected: the company published its enforcing
    web input policy after the input failed and opened its retry wait, and the user presses
    retry before the check job ends that wait. The gate admits the retry with no refusal,
    the retry supersedes the wait and is the next input claimed. The gate's admission binds
    the queue place and a protected conversation keeps stage 1 (stage 2), so the retry is
    queued after the failed input."""
    conversation_id, failed, wait = await _gate_sent_and_failed(client, db, monkeypatch)
    await _publish_web_policy(db)

    pressed = await _press_retry(client, conversation_id, failed.id)

    assert pressed.status_code == 200, pressed.text
    assert "connectionWait" not in pressed.json()
    assert (await _reload(db, wait)).status == "superseded"
    retried = await db.get_one(
        ConversationRunInput, UUID(pressed.json()["inputId"]), populate_existing=True
    )
    assert (retried.client_request_id, retried.status) == (f"agui-retry:{failed.id.hex}", "pending")
    assert (retried.priority, retried.position) == (0, failed.position + 1)
    assert await _gate_refusals(db, conversation_id) == []
    order = [await _claim(db, conversation_id) for _ in range(2)]
    assert [row.id if row else None for row in order] == [retried.id, None]


async def test_a_server_retry_after_the_conversation_became_protected_is_admitted(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A20f: the company publishes its enforcing web input policy after the check job's
    target check, before its retry submission. The gate admits the server's retry, which
    releases the wait, and records no refusal: the admission binds the queue place, so the
    retry is queued after the failed input."""
    conversation_id, failed, wait = await _gate_sent_and_failed(client, db, monkeypatch)
    submit = worker.submit_continuation

    async def published_first(worker_db: AsyncSession, *args: Any) -> None:
        await _publish_web_policy(worker_db)
        await submit(worker_db, *args)

    monkeypatch.setattr(worker, "submit_continuation", published_first)

    await job.check_due_tool_connection_waits()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    assert await _gate_refusals(db, conversation_id) == []
    retried = await db.get_one(
        ConversationRunInput, done.continuation_input_id, populate_existing=True
    )
    assert (retried.client_request_id, retried.status) == (f"agui-retry:{failed.id.hex}", "pending")
    assert (retried.priority, retried.position) == (0, failed.position + 1)


@pytest.mark.parametrize(
    "wait_id",
    [
        pytest.param(UUID("d5d03054-a520-437c-afc1-8918d4af93a3"), id="postal-code"),
        pytest.param(UUID("51bcd77a-1751-4579-8e4d-c3a3578a60d8"), id="phone"),
        pytest.param(UUID("10a3d6b2-aa05-411a-b271-5945795e8229"), id="business-number"),
    ],
)
async def test_the_server_retry_on_a_protected_conversation_is_admitted_for_any_wait_id(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, wait_id: UUID
) -> None:
    """2-A20f for a wait whose id has digits the company's web input policy reads as a
    postal code, a phone or a business number: the server's retry run ID carries the
    wait id, and the gate still admits the retry and releases the wait."""
    real = tool_connection_wait_open._new_wait

    def pinned(**kwargs: Any) -> ToolConnectionWait:
        wait = real(**kwargs)
        wait.id = wait_id
        return wait

    monkeypatch.setattr(tool_connection_wait_open, "_new_wait", pinned)
    conversation_id, failed, wait = await _gate_sent_and_failed(client, db, monkeypatch)
    assert wait.id == wait_id
    submit = worker.submit_continuation

    async def published_first(worker_db: AsyncSession, *args: Any) -> None:
        await _publish_web_policy(worker_db)
        await submit(worker_db, *args)

    monkeypatch.setattr(worker, "submit_continuation", published_first)

    await job.check_due_tool_connection_waits()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    assert await _gate_refusals(db, conversation_id) == []
    retried = await db.get_one(
        ConversationRunInput, done.continuation_input_id, populate_existing=True
    )
    assert (retried.client_request_id, retried.status) == (f"agui-retry:{failed.id.hex}", "pending")


async def _continuing(db: AsyncSession, wait: ToolConnectionWait) -> UUID:
    """The check job has the wait under its lease, about to submit."""
    token = uuid4()
    row = await _reload(db, wait)
    row.status, row.lease_token = "continuing", token
    row.lease_until = utc_now_naive() + timedelta(seconds=60)
    await db.commit()
    return token


async def _server_retry(
    db: AsyncSession, conversation_id: UUID, wait_id: UUID, token: UUID, failed: UUID
) -> Any:
    conversation = await db.get_one(Conversation, conversation_id, populate_existing=True)
    return await ag_ui_server_submission.submit_server_ag_ui_command(
        db,
        context=OWNER,
        user=USER,
        conversation=conversation,
        run_input=ag_ui_server_submission.retry_command(conversation_id, wait_id, failed),
        wait=ag_ui_server_submission.ContinuingWait(wait_id, token),
    )


async def _retries(db: AsyncSession, conversation_id: UUID, failed: UUID) -> list[UUID]:
    return [
        row.id
        for row in await _inputs(db, conversation_id)
        if row.client_request_id == f"agui-retry:{failed.hex}"
    ]


async def test_when_the_user_retry_commits_first_the_server_retry_rolls_back(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A20h race: the user's retry commits while the check job holds the continuing
    wait and starts at once; the server's retry of the same failed input is then refused
    (no longer the latest run, a permanent refusal) and adds nothing."""
    conversation_id, tool, failed, _, wait = await _failed_with_a_wait(db)
    failed_id, wait_id = failed.id, wait.id
    await _connect(db, tool)
    token = await _continuing(db, wait)

    pressed = await _press_retry(client, conversation_id, failed_id)
    assert pressed.status_code == 200, pressed.text
    with pytest.raises(HTTPException) as refused:
        await _server_retry(db, conversation_id, wait_id, token, failed_id)

    assert refused.value.status_code == 404
    done = await db.get_one(ToolConnectionWait, wait_id, populate_existing=True)
    assert (done.status, done.continuation) == ("superseded", "retry_submitted")
    assert await _retries(db, conversation_id, failed_id) == [UUID(pressed.json()["inputId"])]


async def test_when_the_server_retry_commits_first_the_user_retry_is_refused(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A20h race: the server's retry committed first and released its wait; the user's
    retry of the same failed input then finds the server's retry under the same queue key
    and is refused, so the input is retried once."""
    conversation_id, tool, failed, _, wait = await _failed_with_a_wait(db)
    failed_id, wait_id = failed.id, wait.id
    await _connect(db, tool)
    token = await _continuing(db, wait)

    await _server_retry(db, conversation_id, wait_id, token, failed_id)
    pressed = await _press_retry(client, conversation_id, failed_id)

    assert pressed.status_code == 409, pressed.text
    done = await db.get_one(ToolConnectionWait, wait_id, populate_existing=True)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    assert await _retries(db, conversation_id, failed_id) == [done.continuation_input_id]


@pytest.mark.parametrize("by_user", [False, True])
async def test_g02_trial_retry_lineage(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, by_user: bool
) -> None:
    from app.models.execution_contract import ExecutionRequest

    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {TEST_TENANT_ID: [TEST_ORG_ID]})
    cid, failed, wait = await _gate_sent_and_failed(client, db, monkeypatch)
    original = failed.execution_request_id
    assert original
    req = await db.get_one(ExecutionRequest, original, populate_existing=True)
    assert req.state == "waiting"
    if by_user:
        assert (await _press_retry(client, cid, failed.id)).status_code == 200
    else:
        await job.check_due_tool_connection_waits()
        assert (await _reload(db, wait)).status == "released"
    queued = await _claim(db, cid)
    assert queued and queued.execution_request_id
    assert (queued.execution_request_id != original) == by_user
    await db.refresh(req)
    assert req.state == ("failed" if by_user else "succeeded")
    assert len((await db.scalars(select(ExecutionRequest))).all()) == 1 + int(by_user)


async def test_cancel_released_retry_closes_original(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.execution_contract import ExecutionRequest
    from app.services import conversation_run_queue_service as queue

    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {TEST_TENANT_ID: [TEST_ORG_ID]})
    cid, failed, wait = await _gate_sent_and_failed(client, db, monkeypatch)
    original = failed.execution_request_id
    assert original
    await job.check_due_tool_connection_waits()
    done = await _reload(db, wait)
    assert done.continuation_input_id
    item = await db.get_one(
        ConversationRunInput, done.continuation_input_id, populate_existing=True
    )
    await queue.delete_pending_input(
        db, conversation_id=cid, input_id=item.id, context=OWNER, expected_revision=item.revision
    )
    await db.commit()
    assert (
        await db.get_one(ExecutionRequest, original, populate_existing=True)
    ).state == "canceled"
