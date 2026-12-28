"""Tool connection card, steps 3-5 and 3-7: a built-in OAuth tool's provider 401 asks for
the connection, and the recovery fence records the refused write as ``auth_rejected``.

3-A10: in a fenced web chat run a mail send that gets 401 does not fail the run; the card
asks for the connection. After connecting, the resume run's model calls again and the mail
is sent once; the refused call of the first run was never sent (its receipt is
``auth_rejected``, the send is the resume run's). Any other error result stops as before.
3-A13: the requester's own credential becomes ``auth_needed``, so a retry before connecting
asks again instead of repeating the 401; after connecting the resumed run sends.
3-A16: the next recovery generation of the run that reaches the refused call returns the
stored result without calling the tool, and the run does not stop.
Without the runtime flag, or in a run without the connection guard, a 401 ends the call as
before.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command, Interrupt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_auth_context, recovery_tool_middleware
from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
from app.agent_runtime.mcp_auth_context import McpAuthContext, auth_error_result
from app.agent_runtime.mcp_auth_errors import McpAuthError, McpAuthKind
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.agent_runtime.runtime.connection_guard import GUARD_PIN_KEY, ConnectionGuardMiddleware
from app.agent_runtime.runtime.connection_guard_items import ARTIFACT_KEY as GUARD_ARTIFACT
from app.agent_runtime.runtime.connection_guard_policy import (
    ConnectionGuardPolicy,
    CredentialState,
    GuardedTool,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.approvals import recording, service
from app.authz.connection_pins import remember_profiles
from app.chat_recovery.fence import (
    RunFence,
    claim_run_owner,
    lock_run_fence,
    run_fence_scope,
)
from app.chat_recovery.identity import (
    PREPARATION_DIGEST,
    RUNTIME_DIGEST_VERSION,
    pin_recovery_digest,
    recovery_runtime_digest,
)
from app.chat_recovery.receipts import ToolRecoveryBlocked, blocking_receipt_code
from app.config import settings
from app.credentials import tenant_encryption
from app.credentials.boundary import open_values
from app.credentials.creation import CredentialCreation
from app.credentials.oauth_refresh import resolve_oauth_credential
from app.credentials.registry import registry
from app.credentials.run_resolution import credentials_as_stored
from app.guardrails.pinning import pin_run_guardrails
from app.mcp import sdk
from app.models.agent import Agent
from app.models.approval_grant import ApprovalGrant
from app.models.connection_profile import ConnectionProfile
from app.models.conversation import Conversation
from app.models.conversation_run import (
    ConversationRun,
    ConversationRunToolReceipt,
    utc_now_naive,
)
from app.models.credential import Credential
from app.models.mcp_tool import AgentMcpToolLink
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import AgentToolLink, Tool
from app.models.user import User
from app.services import conversation_run_recovery as recovery
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_run_creation import create_run
from app.services.conversation_run_queue_worker_metadata import queue_current_user
from app.services.conversation_run_recovery import _external_effect_needs_review
from app.services.conversation_run_task_registry import RunTaskRegistry
from tests.authz.d04_support import add_server
from tests.authz.f07_support import FakeToolModel, respond
from tests.authz.p14_mock_gmail import (
    DEFINITION,
    MAIL,
    MockGmail,
    bind_gmail,
    gmail_credential,
    gmail_values,
    old_release_reconnect,
)
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.mcp_http_fixture import EXPIRED, refusing, refusing_the_reconnect
from tests.test_connection_guard_pin_p4 import _cfg, _prepare, _recover, _running_run

TOOL_ID = "22222222-2222-2222-2222-222222222222"
TOOL = "gmail_send"
APPROVE = {"decisions": [{"type": "approve"}]}
REJECT = {"decisions": [{"type": "reject"}]}
RETRY = Command(resume=respond("retry"))
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
type Run = RunFence | uuid.UUID


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", True)
    monkeypatch.setattr(builder, "_DATA_DIR", tmp_path)
    for target in (
        "app.agent_runtime.runtime.connection_guard_policy.async_session",
        "app.agent_runtime.mcp_auth_context.async_session",
        "app.agent_runtime.runtime.usage_guard.async_session",
        "app.hooks.builtin.audit_hook.async_session",
        "app.database.async_session",
    ):
        monkeypatch.setattr(target, TestSession)
    mcp_auth_context._BUDGETS.clear()


def _send(message_id: str, call_id: str) -> AIMessage:
    call = ToolCall(id=call_id, name=TOOL, args={}, type="tool_call")
    return AIMessage(id=message_id, content="", tool_calls=[call])


def _model(*responses: BaseMessage) -> FakeToolModel:
    return FakeToolModel(responses=list(responses))


async def _credential(token: str) -> uuid.UUID:
    async with TestSession() as db:
        return (await gmail_credential(db, TEST_USER_ID, token)).id


async def _connect(credential_id: uuid.UUID, token: str) -> None:
    """The user connects again: a new token, and the credential is usable."""
    async with TestSession() as db:
        credential = await db.get_one(Credential, credential_id)
        await tenant_encryption.seal(credential, gmail_values(token), db=db)
        credential.status = "active"
        await db.commit()


async def _status(credential_id: uuid.UUID) -> str:
    async with TestSession() as db:
        return (await db.get_one(Credential, credential_id, populate_existing=True)).status


async def _receipt(run: Run, call_id: str) -> ConversationRunToolReceipt | None:
    run_id = run.run_id if isinstance(run, RunFence) else run
    async with TestSession() as db:
        return await db.get(ConversationRunToolReceipt, (run_id, call_id), populate_existing=True)


async def _gmail_cfg(
    conversation_id: str, agent_id: str, credential_id: uuid.UUID, token: str
) -> Any:
    """A chat run's config with a Gmail tool on the requester's own credential, in the
    shape ``build_tools_config`` emits for a registry tool."""
    async with TestSession() as db:
        await bind_gmail(db, uuid.UUID(TOOL_ID), uuid.UUID(agent_id), credential_id)
        revision = (await db.get_one(Credential, credential_id)).updated_at.isoformat()
    entry = {
        "tool_id": TOOL_ID,
        "definition_key": TOOL,
        "name": TOOL,
        "description": "Send an email",
        "parameters": dict(MAIL),
        "org_id": str(TEST_ORG_ID),
        "scope_user_id": str(TEST_USER_ID),
        "credentials": gmail_values(token),
        "credential_id": str(credential_id),
        "credential_connection_revision": revision,
        "credential_destination": {"allowed_hosts": ["gmail.googleapis.com"], "empty_ok": False},
        "user_id": str(TEST_USER_ID),
        "tenant_id": str(TEST_TENANT_ID),
        "agent_id": agent_id,
        "credential_subject_user_id": str(TEST_USER_ID),
    }
    return _cfg(conversation_id, agent_id, [entry])


class Turn:
    """One run's prepared graph on the conversation's checkpoint thread."""

    def __init__(
        self, run: Run, thread: str, prepare: Callable[[Run], Awaitable[Any]], graph: Any
    ) -> None:
        self.run, self.thread = run, thread
        self.prepare, self.graph = prepare, graph

    @property
    def fence(self) -> RunFence | None:
        return self.run if isinstance(self.run, RunFence) else None

    async def __call__(self, value: Any) -> dict[str, Any]:
        run_id = self.run.run_id if isinstance(self.run, RunFence) else self.run
        config = {
            "configurable": {
                "thread_id": self.thread,
                "moldy_run_id": str(run_id),
                "moldy_tenant_id": str(TEST_TENANT_ID),
            }
        }
        with run_fence_scope(self.fence):
            return await self.graph.ainvoke(value, config, durability="sync")

    async def approve(self, approval: Interrupt) -> dict[str, Any]:
        return await self.answer(approval, reject=False)

    async def answer(self, approval: Interrupt, *, reject: bool) -> dict[str, Any]:
        self.run = await _resume(
            self.run, claimed=bool(self.fence), approval=approval, reject=reject
        )
        self.graph = await self.prepare(self.run)
        return await self(Command(resume={approval.id: REJECT if reject else APPROVE}))


async def _turn(
    monkeypatch: pytest.MonkeyPatch,
    cfg: AgentConfig,
    run: Run,
    model: FakeToolModel,
    saver: MemorySaver,
    thread: str,
) -> Turn:
    async def prepare(current: Run) -> Any:
        components = await _prepare(monkeypatch, cfg, current, model)
        with run_fence_scope(current if isinstance(current, RunFence) else None):
            return builder.build_agent(
                model,
                components.tools,
                components.system_prompt,
                middleware=components.middleware,
                interrupt_on=components.interrupt_on,
                checkpointer=saver,
            )

    return Turn(run, thread, prepare, await prepare(run))


async def _resume(
    parent: Run, *, claimed: bool, approval: Interrupt | None = None, reject: bool = False
) -> Run:
    """The resume run of ``parent`` after its card was answered."""
    parent_id = parent.run_id if isinstance(parent, RunFence) else parent
    async with TestSession() as db:
        row = await db.get_one(ConversationRun, parent_id)
        row.status, row.is_active = "interrupted", False
        assert row.agent_id is not None
        if approval:
            row.interrupt_id = approval.id
        await db.flush()
        if approval:
            [request] = await service.record_pending(
                db,
                row,
                [service.PendingInterrupt(approval.id, approval.value)],
                origin=service.RunOrigin("Mail agent"),
            )
            assert request.status == "pending"
        await db.commit()
        run = await create_run(
            db,
            conversation_id=row.conversation_id,
            agent_id=row.agent_id,
            context=unit_context(TEST_USER_ID),
            source="resume",
            input_preview=None,
            parent_run_id=row.id,
            interrupt_id=row.interrupt_id,
            allow_legacy_resume=approval is None,
        )
        if approval:
            [request] = await recording.claim_resume(
                db,
                parent_run_id=row.id,
                actor_id=row.user_id,
                resumed_run_id=run.id,
                responses={approval.id: REJECT if reject else APPROVE},
            )
            assert request.status == ("rejected" if reject else "approved")
        run.status = "running"
        if not claimed:
            await db.commit()
            return run.id
        fence = claim_run_owner(run, f"worker-{run.id.hex[:6]}")
        await db.commit()
    return fence


async def _until_card(turn: Turn, *, replay: bool = False) -> dict[str, Any]:
    """Ask to send, approve the send, and return the run's pending interrupt payload."""
    asked = await turn({"messages": [HumanMessage("Send the weekly update to the team")]})
    (approval,) = asked["__interrupt__"]
    assert [a["name"] for a in approval.value["action_requests"]] == [TOOL]
    if replay:
        result = await turn(Command(resume={approval.id: APPROVE}))
    else:
        result = await turn.approve(approval)
    (pending,) = result["__interrupt__"]
    return pending.value


def _asks_my_connection(card: dict[str, Any]) -> None:
    assert (card["type"], card["reason"]) == ("auth_required", "expired")
    (item,) = card["items"]
    assert (item["resource_type"], item["resource_id"], item["tool_names"]) == (
        "tool",
        TOOL_ID,
        [TOOL],
    )
    assert (item["fixable_by"], item["connect"]["kind"]) == ("me", "oauth")


@pytest.mark.parametrize("claimed", [False, True], ids=["web-resume", "fenced-resume"])
async def test_a_fenced_mail_send_401_asks_to_connect_and_the_resume_run_sends_once(
    monkeypatch: pytest.MonkeyPatch, claimed: bool
) -> None:
    """3-A10. A web chat's resume run has no fence (a Room's has)."""
    conversation_id, agent_id, first = await _running_run()
    credential_id = await _credential("old-token")
    gmail = MockGmail(accepted="new-token")
    gmail.install(monkeypatch)
    saver, thread = MemorySaver(), str(uuid.uuid4())
    cfg = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")

    parent = await _turn(
        monkeypatch, cfg, first, _model(_send("assistant-send", "call-1")), saver, thread
    )
    _asks_my_connection(await _until_card(parent))
    refused = await _receipt(parent.run, "call-1")
    assert refused is not None and refused.status == "auth_rejected"
    assert gmail.tokens == ["old-token"]

    await _connect(credential_id, "new-token")
    resumed = await _resume(parent.run, claimed=claimed)
    again = _model(_send("assistant-resend", "call-2"), AIMessage(id="done", content="Sent."))
    child = await _turn(
        monkeypatch,
        await _gmail_cfg(conversation_id, agent_id, credential_id, "new-token"),
        resumed,
        again,
        saver,
        thread,
    )
    asked = await child(RETRY)
    (approval,) = asked["__interrupt__"]
    assert [a["name"] for a in approval.value["action_requests"]] == [TOOL]
    (notice,) = [m for m in asked["messages"] if isinstance(m, ToolMessage)]
    assert notice.tool_call_id == "call-1"
    assert notice.artifact[GUARD_ARTIFACT] == {"code": "reconnected"}
    done = await child.approve(approval)

    assert "__interrupt__" not in done and done["messages"][-1].content == "Sent."
    assert gmail.tokens == ["old-token", "new-token"]
    sent = await _receipt(child.run, "call-2")
    assert sent is not None and sent.status == "completed" and sent.approval_grant_id
    assert await _receipt(child.run, "call-1") is None
    refused = await _receipt(parent.run, "call-1")
    assert refused is not None and refused.status == "auth_rejected"


@pytest.mark.parametrize("claimed", [True, False], ids=["fenced", "unfenced"])
async def test_the_requesters_credential_waits_for_the_connection_instead_of_a_second_401(
    monkeypatch: pytest.MonkeyPatch, claimed: bool
) -> None:
    """3-A13: after the 401 the credential is ``auth_needed``; a retry before connecting asks
    again without calling the provider, and after connecting the resumed run sends."""
    conversation_id, agent_id, fence = await _running_run()
    first: Run = fence if claimed else fence.run_id
    credential_id = await _credential("old-token")
    gmail = MockGmail(accepted="new-token")
    gmail.install(monkeypatch)
    saver, thread = MemorySaver(), str(uuid.uuid4())
    stale = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")

    parent = await _turn(
        monkeypatch, stale, first, _model(_send("assistant-send", "call-1")), saver, thread
    )
    _asks_my_connection(await _until_card(parent))
    assert await _status(credential_id) == "auth_needed"

    early = await _resume(parent.run, claimed=claimed)
    retry = _model(_send("assistant-resend", "call-2"), AIMessage(id="done", content="Sent."))
    asked = await (await _turn(monkeypatch, stale, early, retry, saver, thread))(RETRY)
    (pending,) = asked["__interrupt__"]
    _asks_my_connection(pending.value)
    assert gmail.tokens == ["old-token"]

    await _connect(credential_id, "new-token")
    later = await _resume(early, claimed=claimed)
    retry = _model(_send("assistant-resend", "call-2"), AIMessage(id="done", content="Sent."))
    fresh = await _gmail_cfg(conversation_id, agent_id, credential_id, "new-token")
    child = await _turn(monkeypatch, fresh, later, retry, saver, thread)
    asked = await child(RETRY)
    (approval,) = asked["__interrupt__"]
    assert [a["name"] for a in approval.value["action_requests"]] == [TOOL]
    done = await child.approve(approval)

    assert done["messages"][-1].content == "Sent."
    assert gmail.tokens == ["old-token", "new-token"]
    assert await _status(credential_id) == "active"


async def test_a_gmail_reconnection_after_the_card_requires_a_new_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, agent_id, first = await _running_run()
    credential_id = await _credential("old-token")
    gmail = MockGmail(accepted="new-token")
    gmail.install(monkeypatch)
    saver, thread = MemorySaver(), str(uuid.uuid4())
    old = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")
    parent = await _turn(
        monkeypatch, old, first, _model(_send("assistant-send", "call-1")), saver, thread
    )
    asked = await parent({"messages": [HumanMessage("Send the weekly update")]})
    (approval,) = asked["__interrupt__"]

    await _connect(credential_id, "new-token")
    resumed = await _resume(first, claimed=True, approval=approval)
    fresh = await _gmail_cfg(conversation_id, agent_id, credential_id, "new-token")
    child = await _turn(monkeypatch, fresh, resumed, _model(AIMessage("Sent.")), saver, thread)
    reviewed = await child(Command(resume={approval.id: APPROVE}))
    (changed,) = reviewed["__interrupt__"]
    assert changed.value["action_requests"][0]["approval_reason"] == "account_changed"
    assert not gmail.tokens
    assert await _receipt(resumed, "call-1") is None

    done = await child.approve(changed)
    assert "__interrupt__" not in done and done["messages"][-1].content == "Sent."
    assert gmail.tokens == ["new-token"]
    receipt = await _receipt(child.run, "call-1")
    assert receipt and receipt.approval_grant_id and receipt.outcome == "success"


@pytest.mark.parametrize("change", ["reconnected", "refreshed"])
async def test_a_stale_tokens_401_leaves_a_credential_another_run_refreshed_usable(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """3-5: the run read the old token, then the user reconnected or another run refreshed
    the credential; the old token's 401 is not about the stored token, so the credential
    stays ``active`` (marking it would keep the card and the Room checks failing on a
    healthy connection)."""
    conversation_id, agent_id, first = await _running_run()
    async with TestSession() as db:
        expires_in = -60 if change == "refreshed" else 3600
        credential_id = (
            await gmail_credential(db, TEST_USER_ID, "old-token", expires_in=expires_in)
        ).id
    new_token = "refreshed-token" if change == "refreshed" else "new-token"

    async def change_before_reply() -> None:
        if change == "refreshed":
            _google_refreshes(monkeypatch)
            await _refreshed_by_another_run(credential_id)
        else:
            await _connect(credential_id, new_token)

    gmail = MockGmail(accepted=new_token, before_reply=change_before_reply)
    gmail.install(monkeypatch)
    cfg = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")
    turn = await _turn(
        monkeypatch,
        cfg,
        first,
        _model(_send("assistant-send", "call-1")),
        MemorySaver(),
        str(uuid.uuid4()),
    )
    _asks_my_connection(await _until_card(turn))

    assert gmail.tokens == ["old-token"]
    assert await _status(credential_id) == "active"


@pytest.mark.parametrize("later_flags", [True, False], ids=["flags-on", "flags-off"])
async def test_the_next_generation_replays_the_refusal_without_calling_the_tool(
    monkeypatch: pytest.MonkeyPatch, later_flags: bool
) -> None:
    """3-A16: generation 1 recorded the refusal and its worker stopped before the card was
    saved; generation 2 reaches the same call, gets the stored result and asks for the
    connection again, whatever the flags say by then."""
    conversation_id, agent_id, first = await _running_run()
    credential_id = await _credential("old-token")
    gmail = MockGmail(accepted="new-token")
    gmail.install(monkeypatch)
    cfg = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")
    thread = str(uuid.uuid4())

    lost = await _turn(
        monkeypatch, cfg, first, _model(_send("assistant-send", "call-1")), MemorySaver(), thread
    )
    _asks_my_connection(await _until_card(lost))
    assert lost.fence is not None
    second = await _recover(lost.fence)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", later_flags)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", later_flags)
    successor = await _turn(
        monkeypatch, cfg, second, _model(_send("assistant-send", "call-1")), MemorySaver(), thread
    )

    _asks_my_connection(await _until_card(successor, replay=True))
    assert gmail.tokens == ["old-token"]
    receipt = await _receipt(lost.run, "call-1")
    assert receipt is not None and receipt.status == "auth_rejected"
    async with TestSession() as db:
        run = await lock_run_fence(db, second)
        assert (run.status, run.error_code) == ("running", None)


async def test_an_unanswered_send_stops_the_fenced_run_without_reconnecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write without a response may have succeeded. Keep the account and block recovery."""

    async def disconnect() -> None:
        raise httpx.ReadError("response lost")

    conversation_id, agent_id, first = await _running_run()
    credential_id = await _credential("old-token")
    gmail = MockGmail(accepted="old-token", before_reply=disconnect)
    gmail.install(monkeypatch)
    cfg = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")
    turn = await _turn(
        monkeypatch,
        cfg,
        first,
        _model(_send("assistant-send", "call-1"), AIMessage("No further calls.")),
        MemorySaver(),
        str(uuid.uuid4()),
    )

    with pytest.raises(ToolRecoveryBlocked) as stopped:
        await _until_card(turn)

    assert stopped.value.code == "recovery_effect_unconfirmed"
    receipt = await _receipt(turn.run, "call-1")
    assert receipt is not None and (receipt.status, receipt.outcome) == ("started", "unknown")
    assert receipt.approval_grant_id is not None and receipt.result_json is None
    assert gmail.tokens == ["old-token"]
    assert await _status(credential_id) == "active"


@pytest.mark.parametrize("retry_id", ["call-1", "call-2"])
async def test_a_mail_server_error_does_not_authorize_another_send(
    monkeypatch: pytest.MonkeyPatch, retry_id: str
) -> None:
    conversation_id, agent_id, first = await _running_run()
    credential_id = await _credential("old-token")
    gmail = MockGmail(accepted="new-token", refusal=500)
    gmail.install(monkeypatch)
    cfg = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")
    turn = await _turn(
        monkeypatch,
        cfg,
        first,
        _model(
            _send("assistant-send", "call-1"),
            _send("assistant-retry", retry_id),
            AIMessage("No further calls."),
        ),
        MemorySaver(),
        str(uuid.uuid4()),
    )

    asked = await turn({"messages": [HumanMessage("Send the weekly update to the team")]})
    (approval,) = asked["__interrupt__"]
    assert not gmail.tokens
    result = await turn.approve(approval)
    (pending,) = result["__interrupt__"]
    assert pending.id != approval.id
    [requested] = pending.value["action_requests"]
    assert (requested["name"], requested["tool_call_id"]) == (TOOL, retry_id)
    if retry_id != "call-1":
        assert await _receipt(turn.run, retry_id) is None
    [error] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert error.status == "error" and error.tool_call_id == "call-1"
    assert "HTTP 500" in error.content and MAY_HAVE_RUN in error.content
    receipt = await _receipt(turn.run, "call-1")
    assert receipt is not None and (receipt.status, receipt.outcome) == ("completed", "tool_error")
    assert receipt.approval_grant_id is not None
    async with TestSession() as db:
        grant = await db.get_one(ApprovalGrant, receipt.approval_grant_id)
        assert grant.status == "consumed" and grant.consumed_run_id == receipt.run_id
    assert gmail.tokens == ["old-token"]
    declined = await turn.answer(pending, reject=True)
    assert "__interrupt__" not in declined
    assert await _receipt(turn.run, retry_id) is None
    assert gmail.tokens == ["old-token"]
    assert await _status(credential_id) == "active"


@pytest.mark.parametrize("claimed", [True, False], ids=["fenced", "unfenced"])
@pytest.mark.parametrize("change", ["runtime-flag-off", "no-guard"])
async def test_a_401_asks_nobody_to_connect_without_the_flag_or_the_guard(
    monkeypatch: pytest.MonkeyPatch, claimed: bool, change: str
) -> None:
    conversation_id, agent_id, fence = await _running_run()
    first: Run = fence if claimed else fence.run_id
    if change == "runtime-flag-off":
        monkeypatch.setattr(settings, "tool_connection_runtime_enabled", False)
    else:
        async with TestSession() as db:
            run = await db.get_one(ConversationRun, fence.run_id)
            run.metadata_json = {**(run.metadata_json or {}), GUARD_PIN_KEY: False}
            await db.commit()
    credential_id = await _credential("old-token")
    MockGmail(accepted="new-token").install(monkeypatch)
    cfg = await _gmail_cfg(conversation_id, agent_id, credential_id, "old-token")
    turn = await _turn(
        monkeypatch,
        cfg,
        first,
        _model(_send("assistant-send", "call-1"), AIMessage(id="done", content="Not sent.")),
        MemorySaver(),
        str(uuid.uuid4()),
    )

    asked = await turn({"messages": [HumanMessage("Send the weekly update to the team")]})
    (approval,) = asked["__interrupt__"]
    result = await turn.approve(approval)
    assert "__interrupt__" not in result
    [refused] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert (refused.status, refused.content) == ("error", f"[Tool Error] {TOOL}: HTTP 401")
    assert await _status(credential_id) == "active"


async def test_a_recovery_generation_resolves_the_tokens_its_first_generation_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stored work: a takeover resolves the run's tools again, and a refresh there would
    change the credential values ``recovery_runtime_digest`` pinned (the run would stop with
    ``recovery_policy_changed``), so the expired token is read as stored."""
    _conversation_id, agent_id, first = await _running_run()
    async with TestSession() as db:
        credential = await gmail_credential(db, TEST_USER_ID, "expired-token", expires_in=-100)
        tool = Tool(
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            definition_key=TOOL,
            name=TOOL,
            parameters=dict(MAIL),
            credential_mode="shared",
            credential_id=credential.id,
            credential_definition_key=DEFINITION,
        )
        db.add(tool)
        await db.flush()
        db.add(AgentToolLink(agent_id=uuid.UUID(agent_id), tool_id=tool.id))
        run = await db.get_one(ConversationRun, first.run_id)
        run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
        await db.commit()
    refreshed: list[str] = []

    async def refresh(values: dict[str, Any]) -> dict[str, Any]:
        refreshed.append(str(values.get("refresh_token")))
        return {"access_token": "fresh-token", "expires_at": time.time() + 3600}

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refresh)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    monkeypatch.setattr(recovery, "start_conversation_run", AsyncMock())
    resolved: list[AgentConfig] = []
    resolve = recovery.resolve_agent_context

    async def observed(*args: Any, **kwargs: Any) -> AgentConfig:
        cfg = await resolve(*args, **kwargs)
        resolved.append(cfg)
        return cfg

    monkeypatch.setattr(recovery, "resolve_agent_context", observed)

    await recovery.recover_stale_chat_runs(
        session_factory=TestSession,
        company_session=lambda _scope: TestSession(),
        registry=RunTaskRegistry(worker_instance_id="replacement"),
        stale_before=utc_now_naive() - timedelta(minutes=1),
        run_id=first.run_id,
    )

    [cfg] = resolved
    [entry] = [e for e in cfg.tools_config or () if e["definition_key"] == TOOL]
    assert entry["credentials"]["access_token"] == "expired-token"
    assert refreshed == []


def _policy(state: CredentialState) -> ConnectionGuardPolicy:
    tool = GuardedTool(
        name=TOOL,
        resource_type="tool",
        resource_name="Gmail",
        credential_id=str(uuid.uuid4()),
        credential_mode="shared",
        tenant_id=str(TEST_TENANT_ID),
        resource_id=TOOL_ID,
    )

    async def read(_tools: Any) -> dict[str, CredentialState]:
        return {TOOL: state}

    return ConnectionGuardPolicy(
        mode="interrupt", guarded={TOOL: tool}, actor_user_id="me", read_states=read
    )


async def test_another_members_credential_asks_its_owner_and_is_not_marked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marked = AsyncMock()
    monkeypatch.setattr(mcp_auth_context, "mark_credential_auth_needed", marked)
    guard = ConnectionGuardMiddleware(
        _policy(CredentialState("active", "owner", "google_workspace_oauth2", None))
    )
    result = await guard.provider_rejected(TOOL, None)
    assert result is not None
    (item,) = result[1]["mcp_auth_error"]["interrupt"]["items"]
    assert (item["fixable_by"], item["resource_type"], item["resource_id"]) == (
        "owner",
        "tool",
        TOOL_ID,
    )
    marked.assert_not_awaited()


@pytest.mark.parametrize("name", [TOOL, "other_tool"])
async def test_a_401_from_a_tool_without_an_oauth_connection_is_not_a_card(name: str) -> None:
    guard = ConnectionGuardMiddleware(_policy(CredentialState("active", "me", "http_bearer", None)))
    assert await guard.provider_rejected(name, None) is None


def _unauthorized() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send")
    return httpx.HTTPStatusError(
        "401 Unauthorized", request=request, response=httpx.Response(401, request=request)
    )


async def test_only_a_call_that_ends_with_the_401_is_the_providers_refusal() -> None:
    """3-A10: a failure raised after a 401 is another error (the tool may have gone on to
    act), so the call fails as before instead of answering the auth error result."""

    async def send() -> str:
        """Send the mail."""
        raise _unauthorized()

    async def send_again() -> str:
        """Send the mail, trying once more after a refusal."""
        try:
            raise _unauthorized()
        except httpx.HTTPStatusError as refused:
            raise RuntimeError("the second attempt failed") from refused

    refusal = AsyncMock(return_value=("refused", {"mcp_auth_error": {"interrupt": {"a": 1}}}))
    call = {"id": "call-1", "name": TOOL, "args": {}, "type": "tool_call"}
    from app.tool_gateway.contracts import ToolCallContext
    from app.tool_gateway.executors.common import descriptor
    from app.tool_gateway.executors.http import HttpExecutor
    from app.tool_gateway.gateway import Gateway
    from app.tool_gateway.langchain import GatewayTool
    from app.tools.registry import registry as tool_registry
    from app.tools.risk import risk_from_definition

    spec = descriptor(
        "http",
        key="tool:gmail",
        name=TOOL,
        source=TOOL,
        description="Send",
        schema={"type": "object"},
        risk=risk_from_definition(tool_registry.require(TOOL)),
    )

    def wrap(operation: Callable[..., Awaitable[str]]) -> GatewayTool:
        return GatewayTool(
            spec, Gateway(HttpExecutor(spec, operation), timeout_seconds=30), ToolCallContext()
        )

    own, after = wrap(send), wrap(send_again)
    own.on_auth_rejection(refusal)
    after.on_auth_rejection(refusal)

    answered = await own.ainvoke(call)
    assert isinstance(answered, ToolMessage)
    assert (answered.status, answered.tool_call_id, answered.content) == (
        "error",
        "call-1",
        "refused",
    )
    uncertain = await after.ainvoke(call)
    assert isinstance(uncertain, ToolMessage) and uncertain.status == "error"
    assert not uncertain.artifact and uncertain.content == MAY_HAVE_RUN
    refusal.assert_awaited_once_with(TOOL, None)


type Takeover = Callable[[int], Awaitable[RunFence]]
CALL_ID = "tool-call-9"


@pytest.fixture
async def claim(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> Takeover:
    conversation = await db.get(Conversation, await seed_conversation_with_agent())
    assert conversation is not None
    tenant = unit_context(TEST_USER_ID)
    run = ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=tenant.user_id,
        org_id=tenant.org_id,
        tenant_id=tenant.tenant_id,
        source="chat",
        is_active=True,
        status="running",
    )
    db.add(run)
    await db.flush()

    async def own(generation: int) -> RunFence:
        fence = claim_run_owner(run, f"worker-{generation}")
        await db.commit()
        assert fence.generation == generation
        monkeypatch.setattr(recovery_tool_middleware, "current_run_fence", lambda: fence)
        return fence

    return own


def _deliver() -> BaseTool:
    async def deliver() -> str:
        """Send the message to an external mailbox."""
        return "sent"

    return StructuredTool.from_function(coroutine=deliver, name=TOOL)


def _request(tool: BaseTool) -> ToolCallRequest:
    call = ToolCall(id=CALL_ID, name=tool.name, args={}, type="tool_call")
    state = {"messages": [AIMessage(id="assistant-9", content="", tool_calls=[call])]}
    runtime = ToolRuntime(
        state=state,
        context=None,
        config={},
        stream_writer=lambda _chunk: None,
        tool_call_id=CALL_ID,
        store=None,
    )
    return ToolCallRequest(tool_call=call, tool=tool, state=state, runtime=runtime)


async def _refusal(kind: McpAuthKind = "auth_required") -> ToolMessage:
    """The auth error result the model receives (no credential: nothing is marked)."""
    context = McpAuthContext(
        server_url="",
        server_name="Gmail",
        server_id=TOOL_ID,
        credential_id=None,
        credential_mode="shared",
        fixable_by="me",
        connect_kind="oauth",
        granted_scope=None,
        conversation_id=None,
        run_source=None,
        tenant_id=None,
        definition_key="google_workspace_oauth2",
        resource_type="tool",
    )
    status = 401 if kind == "auth_required" else 403
    content, artifact = await auth_error_result(
        McpAuthError(kind, status, error_code="invalid_token", call_unsent=True), context, TOOL
    )
    return ToolMessage(content, artifact=artifact, tool_call_id=CALL_ID, name=TOOL, status="error")


def _same(left: ToolMessage, right: ToolMessage) -> None:
    fields = ("tool_call_id", "name", "content", "status", "artifact")
    assert [getattr(left, f) for f in fields] == [getattr(right, f) for f in fields]


@pytest.mark.parametrize("later_flags", [True, False], ids=["flags-on", "flags-off"])
async def test_a_refused_write_keeps_the_result_the_model_got_and_does_not_block_takeover(
    db: AsyncSession, claim: Takeover, monkeypatch: pytest.MonkeyPatch, later_flags: bool
) -> None:
    """3-A10, 3-A16: the receipt keeps the auth error result; a takeover is not blocked, and
    the next generation answers with it instead of sending. 3-7: every reader understands
    the receipt whatever the flags say by then (a rollback turns them off)."""
    first = await claim(1)
    refusal = await _refusal()
    handler = AsyncMock(return_value=refusal)
    middleware = RecoveryToolMiddleware()

    answered = await middleware.awrap_tool_call(_request(_deliver()), handler)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", later_flags)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", later_flags)

    assert answered is refusal
    receipt = await db.get(ConversationRunToolReceipt, (first.run_id, CALL_ID))
    assert receipt is not None and receipt.status == "auth_rejected"
    _same(ToolMessage.model_validate(receipt.result_json), refusal)
    assert await blocking_receipt_code(db, first.run_id) is None
    for room in (False, True):
        assert not await _external_effect_needs_review(db, first.run_id, room=room)

    await claim(2)
    replayed = await middleware.awrap_tool_call(_request(_deliver()), handler)
    assert isinstance(replayed, ToolMessage)
    _same(replayed, refusal)
    handler.assert_awaited_once()


@pytest.mark.parametrize(
    "flag", ["tool_connection_runtime_enabled", "tool_connection_card_enabled"]
)
async def test_without_the_flags_a_refused_write_stops_as_before(
    db: AsyncSession, claim: Takeover, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    monkeypatch.setattr(settings, flag, False)
    first = await claim(1)
    handler = AsyncMock(return_value=await _refusal())
    with pytest.raises(ToolRecoveryBlocked) as stopped:
        await RecoveryToolMiddleware().awrap_tool_call(_request(_deliver()), handler)
    assert stopped.value.code == "recovery_effect_unconfirmed"
    receipt = await db.get(ConversationRunToolReceipt, (first.run_id, CALL_ID))
    assert receipt is not None and receipt.status == "started"


async def _plain_error() -> ToolMessage:
    return ToolMessage("provider timed out", tool_call_id=CALL_ID, name=TOOL, status="error")


async def _forged_artifact() -> ToolMessage:
    """An error carrying the artifact key without a connection to ask for."""
    return ToolMessage(
        "denied",
        tool_call_id=CALL_ID,
        name=TOOL,
        status="error",
        artifact={"mcp_auth_error": {"interrupt": {}}},
    )


async def _denied() -> ToolMessage:
    return await _refusal("permission_denied")


def _wrapped(original: BaseTool) -> MCPToolWithRetry:
    """An MCP tool wrapped as a run wraps it (retries, the server's auth context)."""
    context = McpAuthContext.from_config(
        {"mcp_server_url": "https://mcp.example/mcp", "mcp_server_name": "Mail"}
    )
    return MCPToolWithRetry(original, max_retries=2, retry_delay=0, auth_context=context)


def _mcp_send(attempts: list[str], first: BaseException) -> MCPToolWithRetry:
    """An MCP send tool whose first attempt raises ``first`` and every later one gets the
    server's 401 to the attempt's first request (what ``sdk.session`` raises then)."""

    async def send() -> str:
        """Send the message to an external mailbox."""
        attempts.append("tools/call")
        if len(attempts) == 1:
            raise first
        request = httpx.Request("POST", "https://mcp.example/mcp")
        response = httpx.Response(
            401, headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}, request=request
        )
        raise sdk.ServerRefusal(
            "401 Unauthorized", request=request, response=response, first_request=True
        )

    return _wrapped(StructuredTool.from_function(coroutine=send, name=TOOL))


def _mcp_server_send(url: str) -> MCPToolWithRetry:
    """The send tool of the MCP server at ``url``, through the real SDK transport."""
    definition = sdk.ToolDefinition(TOOL, "Send the message.", {"type": "object"})
    return _wrapped(
        sdk.as_langchain_tool(definition, lambda: sdk.http_transport("streamable_http", url))
    )


async def test_an_mcp_401_after_a_failed_attempt_stops_the_fenced_run(
    db: AsyncSession, claim: Takeover
) -> None:
    """3-7, 3-A10: the first attempt lost its connection after the server may have sent the mail and
    the retry got 401; the refusal does not show the send had no effect, so the run stops
    as before instead of recording ``auth_rejected`` (a later call would send it twice)."""
    first = await claim(1)
    attempts: list[str] = []
    tool = _mcp_send(attempts, httpx.ReadError("connection lost"))

    async def handler(request: ToolCallRequest) -> ToolMessage:
        return await tool.ainvoke(request.tool_call)

    with pytest.raises(ToolRecoveryBlocked) as stopped:
        await RecoveryToolMiddleware().awrap_tool_call(_request(tool), handler)

    assert stopped.value.code == "recovery_effect_unconfirmed"
    assert attempts == ["tools/call", "tools/call"]
    receipt = await db.get(ConversationRunToolReceipt, (first.run_id, CALL_ID))
    assert receipt is not None and receipt.status == "started"


async def test_an_mcp_401_on_the_first_attempt_is_recorded_as_refused(
    db: AsyncSession, claim: Takeover
) -> None:
    """3-7: the server refused the first request of the call's only attempt, so nothing
    was sent."""
    first = await claim(1)
    with refusing(401, EXPIRED) as url:
        tool = _mcp_server_send(url)

        async def handler(call: ToolCallRequest) -> ToolMessage:
            return await tool.ainvoke(call.tool_call)

        answered = await RecoveryToolMiddleware().awrap_tool_call(_request(tool), handler)

    assert isinstance(answered, ToolMessage) and answered.status == "error"
    receipt = await db.get(ConversationRunToolReceipt, (first.run_id, CALL_ID))
    assert receipt is not None and receipt.status == "auth_rejected"


async def test_an_mcp_401_after_the_server_took_the_call_stops_the_fenced_run(
    db: AsyncSession, claim: Takeover
) -> None:
    """3-7: the server accepted the call's POST, the response stream dropped and the
    reconnect GET got 401. The server may have sent the mail, so the run stops as before
    instead of recording ``auth_rejected`` (after connecting it would be sent again)."""
    first = await claim(1)
    calls: list[str] = []
    with refusing_the_reconnect(calls) as url:
        tool = _mcp_server_send(url)

        async def handler(call: ToolCallRequest) -> ToolMessage:
            return await tool.ainvoke(call.tool_call)

        with pytest.raises(ToolRecoveryBlocked) as stopped:
            await RecoveryToolMiddleware().awrap_tool_call(_request(tool), handler)

    assert stopped.value.code == "recovery_effect_unconfirmed"
    assert calls == [TOOL]
    receipt = await db.get(ConversationRunToolReceipt, (first.run_id, CALL_ID))
    assert receipt is not None and receipt.status == "started"


@pytest.mark.parametrize("result", [_plain_error, _forged_artifact, _denied])
async def test_other_error_results_of_a_write_still_stop(
    db: AsyncSession, claim: Takeover, result: Callable[[], Awaitable[ToolMessage]]
) -> None:
    """3-A10: only an error that asks for a connection proves the provider refused the call."""
    first = await claim(1)
    handler = AsyncMock(return_value=await result())
    with pytest.raises(ToolRecoveryBlocked) as stopped:
        await RecoveryToolMiddleware().awrap_tool_call(_request(_deliver()), handler)
    assert stopped.value.code == "recovery_effect_unconfirmed"
    assert (
        await blocking_receipt_code(db, first.run_id, completed_call_ids={CALL_ID})
        == "recovery_effect_unconfirmed"
    )


async def _own_account(
    db: AsyncSession, kind: str, resource_id: uuid.UUID, token: str
) -> tuple[ConnectionProfile, Credential]:
    """The user's default account for a tool or MCP server that asks each user for one. Its
    token has expired and a refresh would replace it."""
    scope = {"org_id": TEST_ORG_ID, "tenant_id": TEST_TENANT_ID, "user_id": TEST_USER_ID}
    credential = await gmail_credential(db, TEST_USER_ID, token, expires_in=-100)
    account = ConnectionProfile(
        **scope, label=token, credential_id=credential.id, definition_key=DEFINITION
    )
    db.add(account)
    await db.flush()
    await db.execute(update(ResourceCredentialBinding).values(is_default=False))
    db.add(
        ResourceCredentialBinding(
            **scope,
            resource_type=kind,
            resource_id=resource_id,
            profile_id=account.id,
            credential_id=credential.id,
            is_default=True,
        )
    )
    await db.flush()
    return account, credential


async def _stored_token(credential_id: uuid.UUID) -> str:
    async with TestSession() as db:
        return (await open_values(await db.get_one(Credential, credential_id), "run"))[
            "access_token"
        ]


async def _pinned_gmail_run(
    monkeypatch: pytest.MonkeyPatch, *, version: int = 2, own_account: bool = False
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """A recovery-pinned web chat run with the Gmail send tool whose first generation
    prepared with a token that has expired since, then died: ``(run, conversation,
    credential)``. Recovery is on and launching the next generation is recorded.
    ``version=1``: pinned as a run of the previous release was (the token values).
    ``own_account``: the tool asks each user for their account."""
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        resolve_llm_api_key_for_agent,
    )
    conversation_id, agent_id, first = await _running_run()
    context = unit_context(TEST_USER_ID)
    async with TestSession() as db:
        model_key = await create_test_credential(
            db, CredentialCreation("openai", "fixture-key", {"api_key": "fixture-only"}), context
        )
        agent = await db.get_one(Agent, uuid.UUID(agent_id))
        agent.llm_credential_id = model_key.id
        tool = Tool(
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            definition_key=TOOL,
            name=TOOL,
            parameters=dict(MAIL),
            credential_mode="per_user" if own_account else "shared",
            credential_definition_key=DEFINITION,
        )
        db.add(tool)
        await db.flush()
        if own_account:
            _account, credential = await _own_account(db, "tool", tool.id, "first-token")
        else:
            credential = await gmail_credential(db, TEST_USER_ID, "first-token", expires_in=-100)
            tool.credential_id = credential.id
        db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
        await db.commit()
        user = await db.get_one(User, TEST_USER_ID)
        with credentials_as_stored():
            cfg = await resolve_agent_context(
                db,
                uuid.UUID(conversation_id),
                queue_current_user(user),
                context=context,
                contract_chat=first.contract_version == 1,
            )
        guard = await pin_run_guardrails(
            db,
            run_id=first.run_id,
            conversation_id=uuid.UUID(conversation_id),
            context=context,
            agent_id=agent.id,
            runtime_profile=cfg.runtime_profile,
            resume=False,
        )
        run = await db.get_one(ConversationRun, first.run_id)
        pinned = replace(
            cfg, guardrail_rules=guard.rules, guardrail_resolved=True, tool_risk=guard.tool_risk
        )
        assert pin_recovery_digest(run, pinned)
        remember_profiles(run, pinned.tools_config or ())
        if version == 1:
            run.recovery_runtime_digest = recovery_runtime_digest(pinned)
            run.metadata_json = {
                k: v for k, v in (run.metadata_json or {}).items() if k != RUNTIME_DIGEST_VERSION
            }
        run.metadata_json = {**(run.metadata_json or {}), PREPARATION_DIGEST: "1" * 64}
        run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
        credential_id = credential.id
        await db.commit()
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    return first.run_id, uuid.UUID(conversation_id), credential_id


async def _takeover(monkeypatch: pytest.MonkeyPatch, run_id: uuid.UUID) -> ConversationRun:
    launched = AsyncMock()
    monkeypatch.setattr(recovery, "start_conversation_run", launched)
    monkeypatch.setattr(recovery, "resolve_recovery_checkpoint", AsyncMock(return_value=None))
    await recovery.recover_stale_chat_runs(
        session_factory=TestSession,
        company_session=lambda _scope: TestSession(),
        registry=RunTaskRegistry(worker_instance_id="replacement"),
        stale_before=utc_now_naive() - timedelta(minutes=1),
        run_id=run_id,
    )
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, run_id)
        assert (launched.await_count == 1) == (run.error_code is None)
        return run


def _google_refreshes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refresh(_values: dict[str, Any]) -> dict[str, Any]:
        return {"access_token": "refreshed-token", "expires_at": time.time() + 3600}

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refresh)


async def _refreshed_by_another_run(credential_id: uuid.UUID) -> None:
    async with TestSession() as other:
        row = await other.get_one(Credential, credential_id)
        refreshed = await resolve_oauth_credential(other, row)
        assert refreshed.values is not None
        assert refreshed.values["access_token"] == "refreshed-token"


@pytest.mark.parametrize("change", ["unchanged", "refreshed", "marked-then-refreshed"])
async def test_another_runs_refresh_before_the_takeover_does_not_stop_the_recovery(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """3-A16: between the worker's death and the takeover another run of the same user
    refreshed the expired token (same account and connection), possibly after the first
    generation's 401 marked the credential ``auth_needed``. The next generation still
    takes the run over instead of stopping with ``recovery_policy_changed``."""
    run_id, _conversation_id, credential_id = await _pinned_gmail_run(monkeypatch)
    if change == "marked-then-refreshed":
        await _mark_auth_needed(credential_id)
    _google_refreshes(monkeypatch)
    if change != "unchanged":
        await _refreshed_by_another_run(credential_id)

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code, run.owner_generation) == ("running", None, 2)


async def test_a_reconnect_before_the_takeover_still_stops_the_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The connection changed (new tokens, maybe another account): the pin stops the run."""
    run_id, _conversation_id, credential_id = await _pinned_gmail_run(monkeypatch)
    async with TestSession() as db:
        row = await db.get_one(Credential, credential_id)
        await tenant_encryption.seal(row, gmail_values("other-account-token"), db=db)
        await db.commit()

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code) == ("failed", "recovery_policy_changed")


async def _mark_auth_needed(credential_id: uuid.UUID) -> None:
    """The first generation's 401 marked the requester's credential (3-A13)."""
    await mcp_auth_context.mark_credential_auth_needed(
        McpAuthContext(
            server_url="",
            server_name="Gmail",
            server_id=None,
            credential_id=str(credential_id),
            credential_mode="shared",
            fixable_by="me",
            connect_kind="oauth",
            granted_scope=None,
            conversation_id=None,
            run_source=None,
            tenant_id=str(TEST_TENANT_ID),
        )
    )
    assert await _status(credential_id) == "auth_needed"


@pytest.mark.parametrize(
    "steps",
    [
        ("refresh", "reconnect"),
        ("mark", "reconnect"),
        ("mark", "refresh", "reconnect"),
        ("refresh", "reconnect", "mark"),
    ],
    ids="-".join,
)
async def test_a_reconnect_by_the_previous_release_still_stops_the_recovery(
    monkeypatch: pytest.MonkeyPatch, steps: tuple[str, ...]
) -> None:
    """Rolling deploy or code-only rollback: after this release kept the revision (a
    refresh, the ``auth_needed`` mark), the previous release reconnects the credential
    (maybe another account) without knowing the revision column. The pin still stops the
    run instead of sending as the new account, also after a later mark keeps the
    reconnect's revision."""
    run_id, _conversation_id, credential_id = await _pinned_gmail_run(monkeypatch)
    _google_refreshes(monkeypatch)
    for step in steps:
        if step == "mark":
            await _mark_auth_needed(credential_id)
        elif step == "refresh":
            await _refreshed_by_another_run(credential_id)
        else:
            await old_release_reconnect(TestSession, credential_id, "other-account-token")

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code) == ("failed", "recovery_policy_changed")


def _observe_resolution(monkeypatch: pytest.MonkeyPatch) -> list[AgentConfig]:
    resolved: list[AgentConfig] = []
    resolve = recovery.resolve_agent_context

    async def observed(*args: Any, **kwargs: Any) -> AgentConfig:
        cfg = await resolve(*args, **kwargs)
        resolved.append(cfg)
        return cfg

    monkeypatch.setattr(recovery, "resolve_agent_context", observed)
    return resolved


def _token(cfg: AgentConfig) -> str:
    [entry] = [e for e in cfg.tools_config or () if e["definition_key"] == TOOL]
    return entry["credentials"]["access_token"]


async def test_a_version_2_takeover_refreshes_the_expired_token_and_sends_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-A8: the run's token expired while its worker was gone. The next generation
    refreshes it before the tool runs (the version 2 pin follows the connection, not the
    token) and sends the mail once with the new token, without a needless 401 that would
    mark a healthy credential ``auth_needed`` and ask to reconnect."""
    run_id, conversation_id, credential_id = await _pinned_gmail_run(monkeypatch)
    _google_refreshes(monkeypatch)
    resolved = _observe_resolution(monkeypatch)

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code, run.owner_generation) == ("running", None, 2)
    [cfg] = resolved
    assert _token(cfg) == "refreshed-token"
    gmail = MockGmail(accepted="refreshed-token")
    gmail.install(monkeypatch)
    sent = _model(_send("assistant-send", "call-1"), AIMessage(id="done", content="Sent."))
    turn = await _turn(monkeypatch, cfg, run_id, sent, MemorySaver(), str(conversation_id))
    asked = await turn({"messages": [HumanMessage("Send the weekly update to the team")]})
    (approval,) = asked["__interrupt__"]
    assert [a["name"] for a in approval.value["action_requests"]] == [TOOL]
    done = await turn.approve(approval)

    assert "__interrupt__" not in done and done["messages"][-1].content == "Sent."
    assert gmail.tokens == ["refreshed-token"]
    assert await _status(credential_id) == "active"


@pytest.mark.parametrize("refusal", ["transient", "refused"])
async def test_a_takeover_whose_refresh_fails_goes_on_with_the_stored_token(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    """A failed refresh during a version 2 takeover does not stop the run: it resolves the
    token as stored, as a takeover did before, and the tool's 401 handling answers the
    call."""
    run_id, _conversation_id, credential_id = await _pinned_gmail_run(monkeypatch)
    calls: list[str] = []

    async def refresh(_values: dict[str, Any]) -> dict[str, Any]:
        calls.append("refresh")
        if refusal == "transient":
            raise httpx.ConnectError("provider unreachable")
        raise ValueError("invalid_grant")

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refresh)
    resolved = _observe_resolution(monkeypatch)

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code, run.owner_generation) == ("running", None, 2)
    [cfg] = resolved
    assert _token(cfg) == "first-token"
    assert calls == ["refresh"]
    assert await _status(credential_id) == ("active" if refusal == "transient" else "auth_needed")


async def test_a_version_1_takeover_still_reads_the_token_as_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stored work: a run pinned before version 2 pinned the token values, so its takeover
    reads the expired token as stored instead of refreshing it (a refresh would stop it)."""
    run_id, _conversation_id, _credential_id = await _pinned_gmail_run(monkeypatch, version=1)
    calls: list[str] = []

    async def refresh(_values: dict[str, Any]) -> dict[str, Any]:
        calls.append("refresh")
        return {"access_token": "refreshed-token", "expires_at": time.time() + 3600}

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refresh)
    resolved = _observe_resolution(monkeypatch)

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code, run.owner_generation) == ("running", None, 2)
    [cfg] = resolved
    assert _token(cfg) == "first-token"
    assert calls == []


async def test_a_takeover_goes_on_with_the_account_the_run_started_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user made another account the default while the worker was gone."""
    run_id, _conversation_id, credential_id = await _pinned_gmail_run(monkeypatch, own_account=True)
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, run_id)
        [link] = await db.scalars(
            select(AgentToolLink).where(AgentToolLink.agent_id == run.agent_id)
        )
        _account, other = await _own_account(db, "tool", link.tool_id, "other-token")
        await db.commit()
    _google_refreshes(monkeypatch)
    resolved = _observe_resolution(monkeypatch)

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code, run.owner_generation) == ("running", None, 2)
    [cfg] = resolved
    assert _token(cfg) == await _stored_token(credential_id) == "refreshed-token"
    assert await _stored_token(other.id) == "other-token"


async def _approved_run(kind: str, account: str, *, wrote: bool) -> tuple[uuid.UUID, uuid.UUID]:
    """A run resumed by an approval, which pins no takeover, whose worker died: ``(run,
    credential)``. Its agent requires a tool or MCP server on the user's own account, whose
    token has expired. Since then the account became ``account``."""
    conversation_id, agent_id, first = await _running_run()
    async with TestSession() as db:
        if kind == "tool":
            resource: Any = Tool(
                user_id=TEST_USER_ID,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                definition_key=TOOL,
                name=TOOL,
                parameters=dict(MAIL),
            )
            db.add(resource)
            await db.flush()
            link: Any = AgentToolLink(agent_id=uuid.UUID(agent_id), tool_id=resource.id)
        else:
            resource, remote = await add_server(db)
            link = AgentMcpToolLink(agent_id=uuid.UUID(agent_id), mcp_tool_id=remote.id)
        resource.credential_mode, resource.credential_definition_key = "per_user", DEFINITION
        link.required = True
        db.add(link)
        used, credential = await _own_account(db, kind, resource.id, "first-token")
        run = await db.get_one(ConversationRun, first.run_id)
        run.source, run.heartbeat_at = "resume", utc_now_naive() - timedelta(hours=1)
        if account != "unknown":
            key = "tool_id" if kind == "tool" else "mcp_server_id"
            remember_profiles(run, [{key: str(resource.id), "profile_id": str(used.id)}])
        if account == "replaced":
            _account, newer = await _own_account(db, kind, resource.id, "other-token")
            newer.status = "expired"
        elif account in ("revoked", "expired"):
            credential.status = account
        if wrote:
            db.add(
                ConversationRunToolReceipt(
                    run_id=run.id,
                    tenant_id=run.tenant_id,
                    org_id=run.org_id,
                    tool_call_id="sent-mail",
                    tool_name=TOOL,
                    arguments_sha256="5" * 64,
                    effect_kind="external_write",
                    owner_generation=run.owner_generation,
                    status="completed",
                )
            )
        await pin_run_guardrails(
            db,
            run_id=run.id,
            conversation_id=uuid.UUID(conversation_id),
            context=unit_context(TEST_USER_ID),
            agent_id=uuid.UUID(agent_id),
            runtime_profile="standard",
            resume=False,
        )
        credential_id = credential.id
        await db.commit()
    return first.run_id, credential_id


@pytest.mark.parametrize("wrote", [True, False], ids=["wrote", "wrote-nothing"])
@pytest.mark.parametrize("account", ["unknown", "same", "revoked", "expired", "replaced"])
@pytest.mark.parametrize("kind", ["tool", "mcp_server"])
async def test_a_run_no_worker_takes_over_ends_for_what_it_did_and_leaves_the_account_alone(
    monkeypatch: pytest.MonkeyPatch, kind: str, account: str, wrote: bool
) -> None:
    """``unknown``: neither the run nor a parent of it recorded the account it used."""
    run_id, credential_id = await _approved_run(kind, account, wrote=wrote)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    _google_refreshes(monkeypatch)

    run = await _takeover(monkeypatch, run_id)

    reason = "recovery_effect_unconfirmed" if wrote else "recovery_checkpoint_unavailable"
    assert (run.status, run.error_code) == ("failed", reason)
    assert await _stored_token(credential_id) == "first-token"


@pytest.mark.parametrize(
    ("lost", "wrote", "reason"),
    [
        ("agent", True, "recovery_authority_revoked"),
        ("model key", False, "recovery_authority_revoked"),
        ("model key", True, "recovery_effect_unconfirmed"),
    ],
)
async def test_a_run_no_worker_takes_over_still_says_when_its_agent_cannot_run(
    monkeypatch: pytest.MonkeyPatch, lost: str, wrote: bool, reason: str
) -> None:
    """A write to check comes before a setting that is missing, not before lost access."""
    run_id, _credential_id = await _approved_run("tool", "same", wrote=wrote)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    if lost == "agent":
        async with TestSession() as db:
            owner = User(id=uuid.uuid4(), email="owner@test.com", name="Owner")
            db.add(owner)
            await db.flush()
            await db.execute(update(Agent).values(user_id=owner.id))
            await db.commit()
    else:
        monkeypatch.setattr(
            "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
            resolve_llm_api_key_for_agent,
        )

    run = await _takeover(monkeypatch, run_id)

    assert (run.status, run.error_code) == ("failed", reason)


def test_the_revision_is_updated_at_and_a_keep_leaves_it() -> None:
    """A row from before the revision column keeps ``updated_at`` as its revision, so pins,
    digests and consents stored before (and by the previous release) stay valid; a keep
    leaves ``updated_at`` as it was read and records the refresh in ``connection_kept_at``."""
    written = datetime(2026, 12, 1, 8, 0, 0, 123456)
    row = Credential(updated_at=written)
    assert row.connection_revision == written.isoformat()
    row.keep_connection_revision(written)
    assert row.connection_revision == written.isoformat() == row.updated_at.isoformat()
    assert row.connection_kept_at is not None and row.connection_kept_at > written
