"""The server submission of a ``continuing`` retry wait and its result (2-5, D13).

The waits are inserted directly (they are created in P11). The failed input, its run and
the retry command path are real: the server sends the browser's "다시 시도" command under
the wait's own run ID. Only the wake-ups of the queue are spies; where a result is
injected, it is raised from ``accept_start`` inside the real admission transaction.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.authz import denials
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.exceptions import AppError, ConflictError
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import OrganizationMember, Tenant
from app.models.tool import Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import (
    ag_ui_server_submission,
    ag_ui_submission,
    conversation_run_queue_service,
    conversation_run_service,
)
from app.services import conversation_run_queue_worker as queue_worker
from app.services import tool_connection_wait_worker as worker
from app.services.ag_ui_start_input import retry_request_id
from app.services.tool_connection_waits import request_checks
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_tool_connection_wait_check_p9 import (
    _bind,
    _credential,
    _input,
    _missing,
    _reload,
    _tool,
    _wait,
)

pytestmark = pytest.mark.asyncio

_CONSONANT_DIGITS = str.maketrans("0123456789abcdef", "bcdfghjklmnpqrtv")


def _server_run_id(wait_id: UUID) -> str:
    """D13's run ID, ``moldy-conn-`` and the wait id's hex digits in the consonants the
    browser writes its command ids with: the same wait always resubmits under it."""
    return "moldy-conn-" + wait_id.hex.translate(_CONSONANT_DIGITS)


OWNER = unit_context(TEST_USER_ID)


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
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


async def _failed(db: AsyncSession, conversation_id: UUID) -> tuple[ConversationRunInput, UUID]:
    """A chat input whose run failed at its start: the latest run of the conversation."""
    failed = await _input(db, conversation_id)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed is not None and claimed.input.id == failed.id
    await conversation_run_service.transition_run(
        db, claimed.run, "failed", pending_connection=True
    )
    claimed.input.status = "failed"
    await db.commit()
    return failed, claimed.run.id


async def _retry_wait(
    db: AsyncSession, *, bound: bool = True, **values: Any
) -> tuple[UUID, Tool, ConversationRunInput, ToolConnectionWait]:
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    if bound:
        await _bind(db, tool, await _credential(db))
    failed, run_id = await _failed(db, conversation_id)
    wait = await _wait(
        db,
        conversation_id,
        [_missing(tool)],
        kind="retry",
        input_id=failed.id,
        source_run_id=run_id,
        **{"status": "verifying", **values},
    )
    # Mirror open_run_retry_wait after creating this synthetic wait.
    from app.services.execution_contract.admission import request_for_run, wait_for

    req = await request_for_run(db, run_id)
    assert req and req.state == "running"
    req.state = "waiting"
    await wait_for(db, req, "connection", str(wait.id), str(wait.id), run_id)
    await db.commit()
    return conversation_id, tool, failed, wait


async def _tick() -> None:
    await job.check_due_tool_connection_waits()


async def _publish_web_policy(db: AsyncSession) -> None:
    """The company publishes an enforcing web input policy: its standard web chats are
    protected from now on."""
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()


async def _drop_membership(db: AsyncSession) -> None:
    await db.execute(
        delete(OrganizationMember).where(
            OrganizationMember.user_id == TEST_USER_ID, OrganizationMember.org_id == TEST_ORG_ID
        )
    )
    await db.commit()


async def _inputs(db: AsyncSession, conversation_id: UUID) -> list[ConversationRunInput]:
    return list(
        await db.scalars(
            select(ConversationRunInput)
            .where(ConversationRunInput.conversation_id == conversation_id)
            .order_by(ConversationRunInput.created_at)
            .execution_options(populate_existing=True)
        )
    )


async def _receipts(db: AsyncSession, conversation_id: UUID) -> list[str]:
    return list(
        await db.scalars(
            select(AgUiCommandReceipt.public_run_id).where(
                AgUiCommandReceipt.conversation_id == conversation_id
            )
        )
    )


def _raising(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> list[int]:
    """``accept_start`` raises ``error`` inside the real admission transaction."""
    calls: list[int] = []

    async def refuse(**_: Any) -> Any:
        calls.append(1)
        raise error

    monkeypatch.setattr(ag_ui_submission, "accept_start", refuse)
    return calls


async def _continuing(db: AsyncSession, wait: ToolConnectionWait) -> None:
    """Due again: the lease ran out and ``available_at`` passed."""
    row = await _reload(db, wait)
    row.available_at = utc_now_naive() - timedelta(seconds=1)
    if row.lease_until is not None:
        row.lease_until = utc_now_naive() - timedelta(seconds=1)
    await db.commit()


async def test_a_resolved_retry_wait_is_retried_like_the_browser_once(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """D13, 2-4: the browser's retry command at the failed input's place, released in the
    same transaction, audited with the wait and without a client address."""
    conversation_id, _, failed, wait = await _retry_wait(db)
    later = await _input(db, conversation_id)
    assert later.position > failed.position

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    assert (done.lease_token, done.lease_until) == (None, None)
    retry = await db.get_one(ConversationRunInput, done.continuation_input_id)
    assert retry.client_request_id == retry_request_id(failed.id)
    assert (retry.priority, retry.position, retry.status) == (
        failed.priority,
        failed.position,
        "pending",
    )
    assert await _receipts(db, conversation_id) == [_server_run_id(wait.id)]
    audit = (
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "conversation.message_send",
                AuditEvent.target_id == str(conversation_id),
            )
        )
    ).one()
    assert (audit.event_metadata or {})["tool_connection_wait_id"] == str(wait.id)
    assert (audit.ip_address, audit.user_agent) == (None, None)
    assert woken == [conversation_id]

    await _tick()
    assert len(await _inputs(db, conversation_id)) == 3
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    await db.commit()
    assert claimed is not None and claimed.input.id == retry.id
    assert (await _reload(db, wait)).continuation_run_id == claimed.run.id


async def test_a_lost_submission_is_submitted_again_under_the_same_run_id(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """2-A8: the process ends right after the ``continuing`` commit; the claim after the
    lease runs out submits the same command once."""
    conversation_id, _, failed, wait = await _retry_wait(db)
    real = worker.submit_continuation

    async def process_exits(*_: Any) -> None:
        return None

    monkeypatch.setattr(worker, "submit_continuation", process_exits)
    await _tick()
    assert (await _reload(db, wait)).status == "continuing"
    assert await _receipts(db, conversation_id) == []

    monkeypatch.setattr(worker, "submit_continuation", real)
    await _continuing(db, wait)
    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.submit_failures) == ("released", 1)
    assert await _receipts(db, conversation_id) == [_server_run_id(wait.id)]
    await _continuing(db, wait)
    await _tick()
    retries = [row for row in await _inputs(db, conversation_id) if row.id != failed.id]
    assert [row.id for row in retries] == [done.continuation_input_id]
    assert woken == [conversation_id]


async def test_a_released_input_wait_whose_wake_was_lost_runs_through_queue_recovery(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A8 (input): the wake comes after the released commit; when the process ends
    there, the queue recovery runs the input (it is no longer held)."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, [], input_id=sent.id, status="verifying")
    seen: list[str] = []

    async def process_exits(_conversation_id: UUID) -> None:
        async with TestSession() as fresh:
            seen.append((await fresh.get_one(ToolConnectionWait, wait.id)).status)
        raise RuntimeError("process exits")

    monkeypatch.setattr(worker, "dispatch_next_for_conversation", process_exits)
    await _tick()
    assert seen == ["released"]

    recovered: list[UUID] = []

    async def dispatch(conversation_id: UUID) -> None:
        recovered.append(conversation_id)

    monkeypatch.setattr(queue_worker, "dispatch_next_for_conversation", dispatch)
    await queue_worker.recover_conversation_queue()
    assert conversation_id in recovered


async def test_a_web_checked_company_with_its_policy_off_runs_the_server_retry(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """2-A18: the server path runs the web intake like the browser's."""
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    conversation_id, _, _, wait = await _retry_wait(db)

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    assert await _receipts(db, conversation_id) == [_server_run_id(wait.id)]
    assert woken == [conversation_id]


@pytest.mark.parametrize("card", [True, False], ids=["card-flag-on", "card-flag-off"])
async def test_a_connection_error_returns_the_wait_with_the_new_requirements(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID], card: bool
) -> None:
    """2-A19: the start still misses the connection (another one than the stored); the
    wait keeps the internal form of the new requirement. With the card flag off the server
    submission still resolves like the card flag: an active wait is processed to the end
    (rollout)."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", card)
    conversation_id, tool, _, wait = await _retry_wait(db, bound=False, status="continuing")
    row = await _reload(db, wait)
    row.requirements = []
    await db.commit()

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "unresolved")
    assert [item["resource"]["id"] for item in done.requirements] == [str(tool.id)]
    assert done.requirements[0]["subject_user_id"] == str(TEST_USER_ID)
    assert (done.lease_token, done.lease_until) == (None, None)
    assert await _receipts(db, conversation_id) == []
    assert woken == []


def _connection(status: int, *reasons: str, tool: Tool) -> AppError:
    error = AppError("CONNECTION_REQUIRED", "connect", status=status)
    items = [{**_missing(tool), "reason": reason} for reason in reasons]
    error.details = {"connection": requirements.details_of(items)}
    return error


@pytest.mark.parametrize(
    "make",
    [
        lambda tool: AppError("quota_exceeded", "limit", status=429),
        lambda tool: GateRejected(GateReason.DETECTOR_UNAVAILABLE),
        lambda tool: denials.authz_unavailable(),
        lambda tool: OperationalError("SELECT 1", {}, Exception("server closed")),
        lambda tool: asyncpg.InternalClientError(
            "cannot switch to state 12; another operation (2) is in progress"
        ),
        lambda tool: _connection(503, "transient", tool=tool),
    ],
    ids=[
        "usage-limit-429",
        "retryable-503",
        "authz-unavailable",
        "db-operational",
        "db-out-of-step",
        "transient",
    ],
)
async def test_a_retryable_failure_submits_again_sixty_seconds_later(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, make: Any
) -> None:
    """2-A19, 2-A26: the wait stays ``continuing``, not due again before the 60 seconds;
    nothing is lost."""
    conversation_id, tool, _, wait = await _retry_wait(db, status="continuing")
    calls = _raising(monkeypatch, make(tool))
    before = utc_now_naive()

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.submit_failures) == ("continuing", 1)
    assert (done.lease_token, done.lease_until) == (None, None)
    assert before + timedelta(seconds=60) <= done.available_at
    assert done.available_at <= utc_now_naive() + timedelta(seconds=60)
    await _tick()
    assert calls == [1]
    assert await _receipts(db, conversation_id) == []


async def test_the_fifth_retryable_failure_returns_the_wait_to_waiting(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, wait = await _retry_wait(
        db, status="continuing", submit_failures=worker.SUBMIT_FAILURE_LIMIT - 1
    )
    _raising(monkeypatch, AppError("quota_exceeded", "limit", status=429))

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "continue_unavailable")
    assert done.submit_failures == worker.SUBMIT_FAILURE_LIMIT


@pytest.mark.parametrize(
    ("status", "reasons", "expected"),
    [
        (409, ("missing",), "waiting"),
        (503, ("transient", "expired"), "waiting"),
        (503, ("transient",), "continuing"),
    ],
    ids=["409-with-connection", "503-with-a-fixable-item", "503-transient-only"],
)
async def test_connection_requirements_are_judged_before_the_status(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    reasons: tuple[str, ...],
    expected: str,
) -> None:
    """2-A26: first match wins; a 409 carrying requirements is not a refusal."""
    _, tool, _, wait = await _retry_wait(db, status="continuing")
    _raising(monkeypatch, _connection(status, *reasons, tool=tool))

    await _tick()

    assert (await _reload(db, wait)).status == expected


@pytest.mark.parametrize(
    "error",
    [
        HTTPException(404, "Conversation input not found"),
        HTTPException(409, "This input cannot be retried as a new chat turn"),
        ConflictError("AG_UI_RUN_ID_CONFLICT", "The run ID belongs to another request"),
        GateRejected(GateReason.POLICY_BLOCKED),
        GateRejected(GateReason.UNSUPPORTED_FIELD),
        ValueError("not classified"),
    ],
    ids=["not-latest-404", "not-eligible-409", "run-id-conflict", "gate", "protected", "other"],
)
async def test_a_permanent_refusal_supersedes_the_wait_and_frees_the_queue(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID], error: Exception
) -> None:
    """2-A19b."""
    conversation_id, _, _, wait = await _retry_wait(db, status="continuing")
    _raising(monkeypatch, error)

    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.lease_token) == ("superseded", None)
    assert woken == [conversation_id]


async def test_a_target_ended_before_the_submission_supersedes_the_wait_and_frees_the_queue(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A19b: the target check finds a run after the failed one; the wait ends at once,
    nothing is submitted and the queue runs again."""
    conversation_id, _, _, wait = await _retry_wait(db, status="continuing")
    conversation = await db.get_one(Conversation, conversation_id)
    await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,  # type: ignore[arg-type]
        context=OWNER,
        source="chat",
        input_preview="a newer question",
    )
    await db.commit()

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"
    assert await _receipts(db, conversation_id) == []
    assert woken == [conversation_id]


async def test_a_lost_membership_supersedes_a_continuing_wait_unsubmitted(
    db: AsyncSession,
) -> None:
    """data "상태 전이": continuing ── membership gone ──▶ superseded; the cleanup leaves a
    continuing wait to the check job, which submits nothing."""
    conversation_id, _, _, wait = await _retry_wait(db, status="continuing")
    await _drop_membership(db)

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"
    assert await _receipts(db, conversation_id) == []


async def test_a_submission_whose_lease_another_job_took_rolls_back(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """2-5: the admission releases the wait only under its own claim's lease token. Once
    another job took the wait over, the whole command rolls back: no receipt, no retry
    input, nothing woken, and the wait stays with the newer job."""
    newer = uuid4()
    conversation_id, _, failed, wait = await _retry_wait(
        db,
        status="continuing",
        lease_token=newer,
        lease_until=utc_now_naive() + timedelta(seconds=60),
    )
    wait_id, failed_id, order = wait.id, failed.id, (failed.priority, failed.position)
    conversation = await db.get_one(Conversation, conversation_id)

    with pytest.raises(ag_ui_server_submission.WaitNotContinuing):
        await ag_ui_server_submission.submit_server_ag_ui_command(
            db,
            context=OWNER,
            user=CurrentUser(id=TEST_USER_ID, name="Test", email="test@test.com"),
            conversation=conversation,
            run_input=ag_ui_server_submission.retry_command(conversation_id, wait_id, failed_id),
            wait=ag_ui_server_submission.ContinuingWait(wait_id, uuid4()),
            queue_order=order,
        )

    row = await db.get_one(ToolConnectionWait, wait_id, populate_existing=True)
    assert (row.status, row.lease_token) == ("continuing", newer)
    assert await _receipts(db, conversation_id) == []
    assert [queued.id for queued in await _inputs(db, conversation_id)] == [failed_id]
    assert woken == []


async def test_a_server_command_the_web_gate_admits_keeps_the_wait_in_its_audit(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """2-5 "감사 기록": the message audit of a server command names the wait, also when
    the web input gate admitted the command.

    The enforcing gate inspects the run ID, and a random wait ID can read as personal
    data to its detector; this wait's ID is one the detector passes.
    """
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    token = uuid4()
    conversation_id, _, _, wait = await _retry_wait(
        db,
        status="continuing",
        lease_token=token,
        lease_until=utc_now_naive() + timedelta(seconds=60),
        wait_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
    )
    await _publish_web_policy(db)
    conversation = await db.get_one(Conversation, conversation_id)

    await ag_ui_server_submission.submit_server_ag_ui_command(
        db,
        context=OWNER,
        user=CurrentUser(id=TEST_USER_ID, name="Test", email="test@test.com"),
        conversation=conversation,
        run_input={
            "threadId": str(conversation_id),
            "runId": _server_run_id(wait.id),
            "messages": [{"id": "local-hello", "role": "user", "content": "안녕"}],
            "forwardedProps": {},
        },
        wait=ag_ui_server_submission.ContinuingWait(wait.id, token),
    )

    audit = (
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "conversation.message_send",
                AuditEvent.target_id == str(conversation_id),
            )
        )
    ).one()
    metadata = audit.event_metadata or {}
    assert (metadata["decision"], metadata["tool_connection_wait_id"]) == (
        "allowed",
        str(wait.id),
    )
    assert (await _reload(db, wait)).status == "released"
    assert woken == [conversation_id]


async def test_a_newer_run_found_by_the_submission_supersedes_the_wait(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """2-A19b: the target check passed, then the failed run stopped being the latest."""
    conversation_id, _, _, wait = await _retry_wait(db, status="continuing")
    real_target = worker.target_open

    async def newer_run_after_the_check(db: AsyncSession, context: Any, claimed: Any) -> bool:
        still_open = await real_target(db, context, claimed)
        conversation = await db.get_one(Conversation, conversation_id)
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=conversation.agent_id,  # type: ignore[arg-type]
            context=OWNER,
            source="chat",
            input_preview="stop and do this",
        )
        await db.commit()
        return still_open

    monkeypatch.setattr(worker, "target_open", newer_run_after_the_check)

    await _tick()

    assert (await _reload(db, wait)).status == "superseded"
    assert await _receipts(db, conversation_id) == []
    assert woken == [conversation_id]


async def test_a_wait_ended_before_the_commit_rolls_the_submission_back(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, woken: list[UUID]
) -> None:
    """2-A20 (logic): the wait row is checked under its lease token just before commit;
    a cancel that came first leaves no receipt and no input behind."""
    conversation_id, _, failed, wait = await _retry_wait(db, status="continuing")
    real = worker.target_open

    async def canceled_meanwhile(db: AsyncSession, context: Any, claimed: Any) -> bool:
        still_open = await real(db, context, claimed)
        await db.execute(
            update(ToolConnectionWait)
            .where(ToolConnectionWait.id == wait.id)
            .values(status="canceled", lease_token=None, lease_until=None)
        )
        await db.commit()
        return still_open

    monkeypatch.setattr(worker, "target_open", canceled_meanwhile)

    await _tick()

    async with TestSession() as fresh:
        assert (await fresh.get_one(ToolConnectionWait, wait.id)).status == "canceled"
        assert await _receipts(fresh, conversation_id) == []
        assert [row.id for row in await _inputs(fresh, conversation_id)] == [failed.id]
    assert woken == []


async def test_submissions_without_a_result_stop_at_the_fifth_claim(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A20d: each submission outlives its lease; the fifth claim does not submit."""
    _, _, _, wait = await _retry_wait(db, status="continuing")
    submitted: list[UUID] = []

    async def no_result(*_: Any, wait: Any, **__: Any) -> None:
        submitted.append(wait.token)

    monkeypatch.setattr(worker, "submit_server_ag_ui_command", no_result)
    for _ in range(worker.SUBMIT_FAILURE_LIMIT + 1):
        await _continuing(db, wait)
        await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome) == ("waiting", "continue_unavailable")
    assert len(submitted) == worker.SUBMIT_FAILURE_LIMIT


async def test_check_requests_keep_the_sixty_second_submission_spacing(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A20e: after a retryable failure, check requests do not bring the submission
    forward."""
    _, _, _, wait = await _retry_wait(db, status="continuing")
    calls = _raising(monkeypatch, AppError("quota_exceeded", "limit", status=429))
    await _tick()
    spaced = (await _reload(db, wait)).available_at

    for _ in range(3):
        await request_checks(db, {wait.id})
        await db.commit()
    await _tick()

    row = await _reload(db, wait)
    assert (row.status, row.available_at) == ("continuing", spaced)
    assert calls == [1]
    assert await worker.claim_due_waits(db, TEST_TENANT_ID) == []


async def test_a_checkpoint_wait_whose_run_moved_on_ends_superseded_unsent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3-2: the run the wait was recorded for is not the conversation's interrupted run any
    more (here it ended failed), so the server resumes nothing and the wait ends superseded."""
    conversation_id = await seed_conversation_with_agent()
    calls = _raising(monkeypatch, AssertionError("not submitted"))
    _, run_id = await _failed(db, conversation_id)
    conversation = await db.get_one(Conversation, conversation_id)
    token = uuid4()
    wait = ToolConnectionWait(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        target_kind="checkpoint",
        source_run_id=run_id,
        slots=[{"interrupt_id": "auth-1", "auth_request_id": None, "attempt": 1}],
        requirements=[],
        status="continuing",
        lease_token=token,
        lease_until=utc_now_naive() + timedelta(seconds=60),
    )
    db.add(wait)
    await db.commit()
    claimed = worker.ClaimedWait(
        id=wait.id,
        token=token,
        seq=0,
        status="continuing",
        target_kind="checkpoint",
        tenant_id=TEST_TENANT_ID,
        conversation_id=conversation_id,
        user_id=TEST_USER_ID,
        input_id=None,
        source_run_id=run_id,
        requirements=(),
        slots=tuple(wait.slots or ()),
    )

    await worker.submit_continuation(db, OWNER, claimed, token)

    assert calls == []
    assert await db.scalar(select(func.count()).select_from(AgUiCommandReceipt)) == 0
    done = await _reload(db, wait)
    assert (done.status, done.lease_token) == ("superseded", None)
