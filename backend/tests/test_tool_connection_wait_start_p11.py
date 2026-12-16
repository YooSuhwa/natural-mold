"""A browser send that waits for its tool connection instead of failing (2-2, 2-6).

The send goes through the AG-UI chat router with ``X-Moldy-Connection-Wait: 1``. The
agent has a required per-user tool the caller has not connected; tool resolution, the
credential resolver, the queue, the wait rows and the check job are real. Only the check
job's queue wake-up is a spy, and a stream body is cut to one record so a test that gets
a stream does not wait on it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import get_checkpoint_id
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.audit_event import AuditEvent
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.token_usage import TokenUsage
from app.models.tool import Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.routers import conversation_ag_ui_commands as ag_ui_router
from app.schemas.conversation_scope import ConversationBranchMutation
from app.services import ag_ui_submission, conversation_run_queue_service, conversation_run_service
from app.services import tool_connection_wait_worker as worker
from app.services.chat.conversation_mutations import set_active_branch
from app.services.tool_connection_waits import request_checks_after_change
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.login_fixture import fixture_access
from tests.test_ag_ui_command_http import _remote_predecessor
from tests.test_ag_ui_fork_checkpoints import conversation_graph
from tests.test_tool_connection_wait_check_p9 import _bind, _credential, _reload, _tool
from tests.test_tool_connection_wait_outcomes_p9 import (  # noqa: F401
    _oauth_server,
    _owner,
    _provider_down,
    notices,
)
from tests.test_tool_connection_wait_submission_p10 import _publish_web_policy

pytestmark = pytest.mark.asyncio

OWNER = unit_context(TEST_USER_ID)
RECEIPT = "application/vnd.moldy.run-receipt+json"
WAITS = {"X-Moldy-Connection-Wait": "1"}


@pytest.fixture(autouse=True)
def flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)

    async def healthy() -> bool:
        return True

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", healthy)
    monkeypatch.setattr(job, "_last_tenant", None)


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    """The check job's wake-up of a released queue."""
    calls: list[UUID] = []

    async def spy(conversation_id: UUID) -> None:
        calls.append(conversation_id)

    monkeypatch.setattr(worker, "dispatch_next_for_conversation", spy)
    return calls


@pytest.fixture(autouse=True)
def short_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream answer keeps its real headers and ends after one record."""
    real = ag_ui_router.ag_ui_run_response

    async def read(request: Any, context: Any, conversation_id: UUID, public_run_id: str) -> Any:
        response = await real(request, context, conversation_id, public_run_id)

        async def one() -> AsyncIterator[bytes]:
            yield b": attached\n\n"

        response.body_iterator = one()
        return response

    monkeypatch.setattr(ag_ui_router, "ag_ui_run_response", read)


def _body(
    conversation_id: UUID,
    run_id: str = "sdkwaitone",
    *,
    text: str = "find the customer",
    strategy: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "threadId": str(conversation_id),
        "runId": run_id,
        "protocolVersion": "1.0",
        "messages": [{"id": "user1", "role": "user", "content": text}],
    }
    if strategy is not None:
        body["forwardedProps"] = {"moldy": {"strategy": strategy}}
    return body


async def _post(
    client: AsyncClient,
    conversation_id: UUID,
    body: dict[str, Any],
    *,
    waits: bool = True,
    accept: str = "text/event-stream",
) -> Response:
    headers = {"Accept": accept, **(WAITS if waits else {})}
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    return await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs", json=body, headers=headers
    )


async def _rows(db: AsyncSession, model: Any, conversation_id: UUID) -> list[Any]:
    return list(
        await db.scalars(
            select(model)
            .where(model.conversation_id == conversation_id)
            .execution_options(populate_existing=True)
        )
    )


async def _count(db: AsyncSession, model: Any) -> int:
    return int(await db.scalar(select(func.count()).select_from(model)) or 0)


async def _nothing_kept(db: AsyncSession, conversation_id: UUID) -> None:
    for model in (ConversationRunInput, ToolConnectionWait, AgUiCommandReceipt, ConversationRun):
        assert await _rows(db, model, conversation_id) == [], model.__name__


async def _shared_tool(db: AsyncSession, conversation_id: UUID, *, owner: UUID) -> Tool:
    """A required tool on ``owner``'s shared credential, which is disabled."""
    tool = await _tool(db, conversation_id, "billing_lookup")
    credential = await _credential(db, user_id=owner, status="disabled")
    tool.user_id = owner
    tool.credential_mode, tool.credential_id = "shared", credential.id
    await db.commit()
    return tool


async def test_a_send_without_its_connection_is_kept_with_a_wait_until_connected(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """2-2, 2-A1 (server side): the question is saved pending with a wait and answered as
    JSON with the input headers; nothing runs or is counted until the connection is made,
    then the released input is claimed once."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    started = utc_now_naive()

    response = await _post(client, conversation_id, _body(conversation_id))

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(RECEIPT)
    [queued] = await _rows(db, ConversationRunInput, conversation_id)
    [wait] = await _rows(db, ToolConnectionWait, conversation_id)
    body = response.json()
    assert body == {
        "inputId": str(queued.id),
        "connectionWait": {
            "waitId": str(wait.id),
            "requirements": body["connectionWait"]["requirements"],
        },
    }
    [shown] = body["connectionWait"]["requirements"]
    assert (shown["reason"], shown["fixable_by"], shown["required"]) == ("missing", "me", True)
    assert shown["resource"] == {"type": "tool", "id": str(tool.id), "name": tool.name}
    assert shown["tool_names"] == [tool.name]
    assert shown["connect"]["kind"] == "binding"
    assert "subject_user_id" not in shown
    assert response.headers["x-run-id"] == "sdkwaitone"
    assert response.headers["x-moldy-input-id"] == str(queued.id)
    assert response.headers["x-moldy-input-status"] == "pending"
    assert int(response.headers["x-moldy-input-position"]) == queued.position
    assert int(response.headers["x-moldy-input-revision"]) == queued.revision
    assert response.headers["x-moldy-message-id"] == str(queued.id)
    assert queued.status == "pending"
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "input",
        "verifying",
        queued.id,
        None,
    )
    assert (wait.user_id, wait.org_id, wait.tenant_id) == (
        TEST_USER_ID,
        TEST_ORG_ID,
        TEST_TENANT_ID,
    )
    assert started - timedelta(seconds=1) <= wait.available_at <= utc_now_naive()
    [kept] = wait.requirements
    assert kept["subject_user_id"] == str(TEST_USER_ID)
    assert kept["resource"]["id"] == str(tool.id)
    assert await _rows(db, ConversationRun, conversation_id) == []
    assert await _count(db, TokenUsage) == 0

    credential = await _credential(db)
    await _bind(db, tool, credential)
    async with TestSession() as session:
        await request_checks_after_change(
            session,
            tenant_id=TEST_TENANT_ID,
            credential_id=credential.id,
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
        )
    await job.check_due_tool_connection_waits()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "dispatched")
    assert woken == [conversation_id]
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    await db.commit()
    assert claimed is not None and claimed.input.id == queued.id
    assert (await _reload(db, wait)).continuation_run_id == claimed.run.id
    assert len(await _rows(db, ConversationRun, conversation_id)) == 1


async def test_a_connection_made_while_the_send_was_saved_releases_at_the_first_check(
    client: AsyncClient, db: AsyncSession, woken: list[UUID]
) -> None:
    """2-A30: the other tab's connection asked for a check before the wait row existed, so
    nothing asks again; the new wait is due at once and the first check releases it."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)

    response = await _post(client, conversation_id, _body(conversation_id))
    assert response.status_code == 200, response.text
    await _bind(db, tool, await _credential(db))

    await job.check_due_tool_connection_waits()

    [wait] = await _rows(db, ToolConnectionWait, conversation_id)
    assert (wait.status, wait.continuation) == ("released", "dispatched")
    assert woken == [conversation_id]
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    await db.commit()
    assert claimed is not None and claimed.input.id == wait.input_id


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        ("missing", 409, "credential_binding_required"),
        ("disabled_shared", 422, "CREDENTIAL_SUBJECT_MISMATCH"),
    ],
)
async def test_without_the_wait_header_the_send_is_refused_like_stage_one(
    client: AsyncClient, db: AsyncSession, kind: str, status: int, code: str
) -> None:
    """2-A8c: an older browser that does not send the header gets the stage-1 refusal with
    its requirement and nothing is kept; the same send with the header waits."""
    conversation_id = await seed_conversation_with_agent()
    if kind == "missing":
        await _tool(db, conversation_id)
    else:
        await _shared_tool(db, conversation_id, owner=TEST_USER_ID)

    refused = await _post(client, conversation_id, _body(conversation_id), waits=False)

    assert refused.status_code == status, refused.text
    error = refused.json()["error"]
    assert error["code"] == code
    [item] = error["details"]["connection"]["requirements"]
    assert item["reason"] == ("missing" if kind == "missing" else "expired")
    await _nothing_kept(db, conversation_id)

    waiting = await _post(client, conversation_id, _body(conversation_id, "sdkwaittwo"))
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()["connectionWait"]["requirements"][0]["reason"] == item["reason"]


@pytest.mark.parametrize(
    ("strategy", "accept"), [(None, "text/event-stream"), ("enqueue", RECEIPT)]
)
async def test_a_send_that_asks_for_the_wait_in_its_address_waits_as_with_the_header(
    client: AsyncClient, db: AsyncSession, strategy: str | None, accept: str
) -> None:
    """2-2, 2-A8c, rollout: a browser may ask for the wait with ``connectionWait=1`` in the
    address and no wait header, which an older server's CORS list refuses before the send;
    the send, from the composer or the queue, waits and gets the same answer."""
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))

    response = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs?connectionWait=1",
        json=_body(conversation_id, strategy=strategy),
        headers={"Accept": accept},
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(RECEIPT)
    [queued] = await _rows(db, ConversationRunInput, conversation_id)
    [wait] = await _rows(db, ToolConnectionWait, conversation_id)
    assert response.json()["inputId"] == str(queued.id)
    assert response.json()["connectionWait"]["waitId"] == str(wait.id)
    assert (queued.status, wait.input_id) == ("pending", queued.id)


async def test_with_the_wait_flag_off_the_send_is_refused_like_stage_one(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rollout: the header alone does not make a wait."""
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)

    refused = await _post(client, conversation_id, _body(conversation_id))

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["details"]["connection"]["requirements"]
    await _nothing_kept(db, conversation_id)


async def test_a_send_refused_by_the_protection_recheck_keeps_neither_input_nor_wait(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A12: the company publishes its enforcing web input policy after the send read the
    policy as off. The recheck before the save refuses the send; neither the question nor
    a wait is kept."""
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    read = ag_ui_submission.prepare_web_intake

    async def published_meanwhile(*args: Any, **kwargs: Any) -> Any:
        intake = await read(*args, **kwargs)
        async with TestSession() as other:
            await _publish_web_policy(other)
        return intake

    monkeypatch.setattr(ag_ui_submission, "prepare_web_intake", published_meanwhile)

    refused = await _post(client, conversation_id, _body(conversation_id))

    assert refused.status_code == 503, refused.text
    assert refused.json()["error"]["code"] == "CONVERSATION_GATE_STALE_POLICY"
    await _nothing_kept(db, conversation_id)


async def test_an_interrupt_that_waits_keeps_the_running_run_and_a_resend_gets_the_same_answer(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A15: the waiting interrupt input does not stop the run in progress, and the
    browser's resend of the same run ID gets the same JSON with one input and one wait."""
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    predecessor = await _remote_predecessor(db, conversation_id)
    body = _body(conversation_id, strategy="interrupt")

    first = await _post(client, conversation_id, body)
    again = await _post(client, conversation_id, body)

    assert first.status_code == again.status_code == 200, (first.text, again.text)
    assert first.json() == again.json()
    assert again.headers["content-type"].startswith(RECEIPT)
    assert again.headers["x-moldy-input-id"] == first.json()["inputId"]
    [queued] = await _rows(db, ConversationRunInput, conversation_id)
    [wait] = await _rows(db, ToolConnectionWait, conversation_id)
    assert (queued.priority, queued.status) == (100, "pending")
    assert first.json()["connectionWait"]["waitId"] == str(wait.id)
    assert len(await _rows(db, AgUiCommandReceipt, conversation_id)) == 1
    await db.refresh(predecessor)
    assert (predecessor.status, predecessor.cancel_reason) == ("running", None)
    steer = await db.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(
            AuditEvent.run_id == str(predecessor.id),
            AuditEvent.action == "conversation.run_steer_request",
        )
    )
    assert steer == 0


async def test_a_resend_after_the_wait_finished_gets_today_s_answer(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A15: once the wait is over the resend follows the receipt path (a queue receipt
    here, a stream without it)."""
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    body = _body(conversation_id)
    first = await _post(client, conversation_id, body)
    assert first.status_code == 200, first.text
    [wait] = await _rows(db, ToolConnectionWait, conversation_id)
    wait.status, wait.continuation = "released", "dispatched"
    await db.commit()

    receipt = await _post(client, conversation_id, body, accept=RECEIPT)
    stream = await _post(client, conversation_id, body)

    assert receipt.status_code == 200, receipt.text
    assert receipt.json() == {"inputId": first.json()["inputId"]}
    assert stream.status_code == 200, stream.text
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.headers["x-moldy-input-id"] == first.json()["inputId"]


async def test_a_transient_connection_problem_is_refused_without_a_wait(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-2: any transient requirement keeps the stage-1 503, even next to a missing one."""
    _provider_down(monkeypatch)
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    await _oauth_server(db, conversation_id)

    refused = await _post(client, conversation_id, _body(conversation_id))

    assert refused.status_code == 503, refused.text
    error = refused.json()["error"]
    assert error["code"] == "CREDENTIAL_TEMPORARILY_UNAVAILABLE"
    assert [item["reason"] for item in error["details"]["connection"]["requirements"]] == [
        "transient"
    ]
    await _nothing_kept(db, conversation_id)


async def test_a_protected_conversation_keeps_the_stage_one_refusal(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A17c (start): under the company's enforcing web input policy the send is refused
    as in stage 1 and no wait is made."""
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    await _publish_web_policy(db)

    refused = await _post(client, conversation_id, _body(conversation_id, "sdkprotectedsend"))

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "credential_binding_required"
    await _nothing_kept(db, conversation_id)


async def _answered_turn(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, conversation_id: UUID
) -> tuple[str, str]:
    """One answered turn in the conversation's checkpoints, its head selected: the turn's
    first checkpoint (where an edit forks) and the head (where a regeneration forks)."""
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    graph = conversation_graph(saver)
    config: RunnableConfig = {
        "configurable": run_configurable(str(conversation_id), uuid4(), TEST_TENANT_ID)
    }
    await graph.ainvoke({"messages": [HumanMessage(content="find the customer")]}, config)
    head = get_checkpoint_id((await graph.aget_state(config)).config)
    assert head
    first = [record async for record in saver.alist(config)][-1].checkpoint["id"]
    await set_active_branch(db, ConversationBranchMutation(conversation_id, OWNER, head))
    await db.commit()
    return first, head


@pytest.mark.parametrize("operation", ["edit", "regenerate"])
async def test_an_edit_or_a_regeneration_keeps_the_stage_one_refusal(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """2-2, 2-A17c (start): a fork of an answered turn with the header is refused as in
    stage 1, with its requirement; it neither runs without the required tool nor waits."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    first, head = await _answered_turn(db, monkeypatch, conversation_id)
    body: dict[str, Any] = {
        "threadId": str(conversation_id),
        "runId": f"sdkfork{operation}",
        "protocolVersion": "1.0",
        "messages": (
            [{"id": "user-edit", "role": "user", "content": "find the other customer"}]
            if operation == "edit"
            else []
        ),
        "forwardedProps": {
            "moldy": {
                "operation": operation,
                "checkpointId": first if operation == "edit" else head,
                "expectedHead": head,
            }
        },
    }

    refused = await _post(client, conversation_id, body)

    assert refused.status_code == 409, refused.text
    error = refused.json()["error"]
    assert error["code"] == "credential_binding_required"
    [item] = error["details"]["connection"]["requirements"]
    assert (item["reason"], item["resource"]["id"]) == ("missing", str(tool.id))
    await _nothing_kept(db, conversation_id)


async def test_a_retry_the_user_presses_keeps_the_stage_one_refusal(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A17c (start): the bubble's retry with the header is refused as in stage 1."""
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    failed = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id="request-failed",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "find the customer"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed is not None and claimed.input.id == failed.id
    await conversation_run_service.transition_run(db, claimed.run, "failed")
    claimed.input.status = "failed"
    await db.commit()
    retry = {
        "threadId": str(conversation_id),
        "runId": "sdkretryfailed",
        "protocolVersion": "1.0",
        "messages": [],
        "forwardedProps": {"moldy": {"operation": "retry", "retryInputId": str(failed.id)}},
    }

    refused = await _post(client, conversation_id, retry)

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "credential_binding_required"
    assert await _rows(db, ToolConnectionWait, conversation_id) == []
    assert len(await _rows(db, ConversationRunInput, conversation_id)) == 1


async def test_an_owner_repair_wait_tells_the_owner_after_it_is_saved(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    notices: list[set[str]],  # noqa: F811
) -> None:
    """2-6: the requirement only the owner can fix (the owner's shared account is unusable)
    waits, and after the save the owner is told once; the wait records it."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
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

    response = await _post(client, conversation_id, _body(conversation_id))

    assert response.status_code == 200, response.text
    [shown] = response.json()["connectionWait"]["requirements"]
    assert (shown["reason"], shown["connect"]["kind"]) == ("owner_repair", "notify_owner")
    assert notices == [{str(shared_id)}]
    [wait] = await _rows(db, ToolConnectionWait, conversation_id)
    assert [item["connect"]["owner_notified"] for item in wait.requirements] == [True]
    assert [queued.status for queued in await _rows(db, ConversationRunInput, conversation_id)] == [
        "pending"
    ]
