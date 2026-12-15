"""The step-up count kept on the run (3-3, 3-A6).

A conversation's MCP server and tool steps up at most twice (``MAX_STEP_UP_ATTEMPTS``).
With the runtime flag the count is also written to the run's
``metadata_json["scope_upgrade_attempts"]``, so another process continues it: a resume run
from its parent's, a new run from the conversation's latest. Process memory is cleared to
stand for the other process. The runs are real rows; the MCP call is the typed error.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_auth_context
from app.agent_runtime.mcp_auth_context import McpAuthContext, auth_error_result
from app.agent_runtime.mcp_auth_errors import McpAuthError
from app.config import settings
from app.credentials.mcp_oauth_step_up import ScopeChallenge
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

pytestmark = pytest.mark.asyncio

SERVER = "0f0f0f0f-aaaa-bbbb-cccc-0f0f0f0f0f0f"
OTHER_SERVER = "1e1e1e1e-aaaa-bbbb-cccc-1e1e1e1e1e1e"
TOOL = "post_message"
KEY = "scope_upgrade_attempts"


@pytest.fixture(autouse=True)
def runtime_on(monkeypatch: pytest.MonkeyPatch) -> None:
    for flag in ("tool_connection_card_enabled", "tool_connection_runtime_enabled"):
        monkeypatch.setattr(settings, flag, True)
    monkeypatch.setattr(mcp_auth_context, "async_session", TestSession)
    mcp_auth_context._BUDGETS.clear()


def _context(
    conversation_id: UUID, server_id: str = SERVER, url: str | None = None
) -> McpAuthContext:
    return McpAuthContext(
        server_url=url or f"https://mcp.example.test/{server_id}",
        server_name="Slack",
        server_id=server_id,
        credential_id=str(uuid4()),
        credential_mode="per_user",
        fixable_by="me",
        connect_kind="oauth",
        granted_scope="read",
        conversation_id=str(conversation_id),
        run_source="chat",
        tenant_id=str(TEST_TENANT_ID),
    )


async def _ask(context: McpAuthContext, run_id: UUID) -> dict[str, Any]:
    """One ``insufficient_scope`` answer to the run's call; the ``mcp_auth_error`` payload."""
    refused = McpAuthError(
        "insufficient_scope", 403, challenge=ScopeChallenge(scope="write", resource_metadata=None)
    )
    _content, artifact = await auth_error_result(refused, context, TOOL, run_id=str(run_id))
    return artifact["mcp_auth_error"]


async def _run(
    db: AsyncSession,
    conversation_id: UUID,
    *,
    source: str = "chat",
    parent: UUID | None = None,
    metadata: dict[str, Any] | None = None,
    age: int = 0,
) -> UUID:
    conversation = await db.get_one(Conversation, conversation_id)
    run = ConversationRun(
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        source=source,
        status="running",
        parent_run_id=parent,
        metadata_json=metadata,
        created_at=utc_now_naive() - timedelta(minutes=age),
    )
    db.add(run)
    await db.commit()
    return run.id


async def _metadata(run_id: UUID) -> dict[str, Any]:
    async with TestSession() as db:
        return (await db.get_one(ConversationRun, run_id)).metadata_json or {}


async def test_a_resume_run_in_another_process_does_not_ask_a_third_time(
    db: AsyncSession,
) -> None:
    """3-A6: two step-ups in the first run; its resume, run by a process that never saw
    them, fails the third call with the model-facing error and no card."""
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    first = await _run(db, conversation_id, age=5)
    asked = [await _ask(context, first) for _ in range(2)]
    assert all(payload["interrupt"] is not None for payload in asked)
    assert (await _metadata(first))[KEY] == {SERVER: {TOOL: 2}}
    resumed = await _run(db, conversation_id, source="resume", parent=first)
    mcp_auth_context._BUDGETS.clear()

    third = await _ask(context, resumed)

    assert (third["interrupt"], third["step_up_exhausted"]) == (None, True)
    assert (await _metadata(resumed)).get(KEY) is None


async def test_a_resume_run_starts_from_its_parents_count(db: AsyncSession) -> None:
    """3-3: a resume run continues its parent's count, not a later run's smaller one."""
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    parent = await _run(db, conversation_id, metadata={KEY: {SERVER: {TOOL: 2}}}, age=10)
    await _run(db, conversation_id, metadata={KEY: {SERVER: {TOOL: 1}}}, age=5)
    resumed = await _run(db, conversation_id, source="resume", parent=parent)

    payload = await _ask(context, resumed)

    assert (payload["interrupt"], payload["step_up_exhausted"]) == (None, True)


async def test_a_new_run_starts_from_the_conversations_latest_count(db: AsyncSession) -> None:
    """3-3: a new turn of the conversation continues the latest run that kept a count."""
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    await _run(db, conversation_id, metadata={KEY: {SERVER: {TOOL: 2}}}, age=10)
    await _run(db, conversation_id, age=5)
    latest = await _run(db, conversation_id)

    payload = await _ask(context, latest)

    assert (payload["interrupt"], payload["step_up_exhausted"]) == (None, True)


async def test_runs_without_a_count_step_up_as_before(db: AsyncSession) -> None:
    """Stored work: runs from before the count have no key; the first step-up asks, and
    the count starts at one, the larger of memory and the run."""
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    await _run(db, conversation_id, metadata={"refusal_retried": True}, age=5)
    run_id = await _run(db, conversation_id)

    payload = await _ask(context, run_id)

    assert payload["interrupt"]["reason"] == "scope_upgrade"
    assert (await _metadata(run_id))[KEY] == {SERVER: {TOOL: 1}}


async def test_the_count_merges_only_its_key(db: AsyncSession) -> None:
    """3-3: the run's other metadata stays, and so do the counts of other servers it
    inherited."""
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    await _run(db, conversation_id, metadata={KEY: {OTHER_SERVER: {TOOL: 2}}}, age=5)
    run_id = await _run(db, conversation_id, metadata={"refusal_retried": True})

    await _ask(context, run_id)

    assert await _metadata(run_id) == {
        "refusal_retried": True,
        KEY: {OTHER_SERVER: {TOOL: 2}, SERVER: {TOOL: 1}},
    }


async def test_process_memory_that_counted_more_wins(db: AsyncSession) -> None:
    """3-3: this process already counted a step-up the runs do not show (a run from before
    the count); the larger count is used and recorded."""
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    run_id = await _run(db, conversation_id)
    memory = mcp_auth_context.step_up_budget(f"conversation:{conversation_id}")
    memory.attempts[(SERVER, TOOL)] = 1

    assert (await _ask(context, run_id))["interrupt"] is not None
    assert (await _metadata(run_id))[KEY] == {SERVER: {TOOL: 2}}
    assert (await _ask(context, run_id))["step_up_exhausted"] is True


async def test_without_the_runtime_flag_only_process_memory_counts(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rollout: 3-3 follows the runtime flag; without it nothing is written and another
    process starts again from zero, as before."""
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    first = await _run(db, conversation_id, age=5)
    assert all([(await _ask(context, first))["interrupt"] is not None for _ in range(2)])
    assert (await _ask(context, first))["step_up_exhausted"] is True
    assert (await _metadata(first)).get(KEY) is None
    resumed = await _run(db, conversation_id, source="resume", parent=first)
    mcp_auth_context._BUDGETS.clear()

    assert (await _ask(context, resumed))["interrupt"] is not None


@pytest.mark.parametrize("replace_process", [False, True], ids=["same_process", "new_process"])
async def test_servers_sharing_a_url_each_get_their_own_two_step_ups(
    db: AsyncSession, replace_process: bool
) -> None:
    """3-3 (S06): the count is per conversation, server id and tool. Two servers with the
    same URL and tool name each step up twice; only each one's third call is refused,
    whether this process keeps its memory or another process takes over between calls."""
    conversation_id = await seed_conversation_with_agent()
    url = "https://mcp.example.test/shared"
    first, second = (
        _context(conversation_id, SERVER, url),
        _context(conversation_id, OTHER_SERVER, url),
    )
    run_id = await _run(db, conversation_id)
    for _ in range(2):
        assert (await _ask(first, run_id))["interrupt"] is not None
    if replace_process:
        mcp_auth_context._BUDGETS.clear()
    assert (await _ask(first, run_id))["step_up_exhausted"] is True

    for _ in range(2):
        assert (await _ask(second, run_id))["interrupt"] is not None
    assert (await _ask(second, run_id))["step_up_exhausted"] is True
    assert (await _metadata(run_id))[KEY] == {SERVER: {TOOL: 2}, OTHER_SERVER: {TOOL: 2}}


async def test_servers_sharing_a_url_are_counted_apart_without_the_runtime_flag(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S06 with only process memory counting: still per server id, not per URL."""
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    url = "https://mcp.example.test/shared"
    first, second = (
        _context(conversation_id, SERVER, url),
        _context(conversation_id, OTHER_SERVER, url),
    )
    run_id = await _run(db, conversation_id)

    for context in (first, first, second, second):
        assert (await _ask(context, run_id))["interrupt"] is not None
    for context in (first, second):
        assert (await _ask(context, run_id))["step_up_exhausted"] is True


async def test_a_count_under_another_key_neither_breaks_nor_applies(db: AsyncSession) -> None:
    """Stored work: every build wrote the count by server id. A count under any other key
    (a URL, a malformed value) is not this server's: the first step-up asks, and the other
    key is kept as it was."""
    conversation_id = await seed_conversation_with_agent()
    context = _context(conversation_id)
    stored = {context.server_url: {TOOL: 2}, SERVER: "2"}
    await _run(db, conversation_id, metadata={KEY: stored}, age=5)
    run_id = await _run(db, conversation_id)

    assert (await _ask(context, run_id))["interrupt"] is not None
    assert (await _metadata(run_id))[KEY] == {context.server_url: {TOOL: 2}, SERVER: {TOOL: 1}}
