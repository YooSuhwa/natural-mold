"""I-06 / plan 8.8: the conversation checkpointer gate blocks before the pool."""

from __future__ import annotations

import ast
import uuid

import pytest

from app.agent_runtime.conversation_checkpointer import (
    conversation_checkpointer,
    run_answers,
    run_branch_head,
)
from app.authz.org_context import OrgContext
from app.database import SessionTenant
from app.exceptions import NotFoundError
from tests.app_sources import app_sources_with
from tests.authz.agent_execution_runtime_fixture import seed_runtime_run
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession

SAVER = object()
UNGATED_CHECKPOINTER_SITES = {
    "agent_runtime/checkpointer.py": 1,
    "agent_runtime/conversation_checkpointer.py": 1,
    "agent_runtime/langgraph_pending_inputs.py": 1,
    "agent_runtime/prepared_run_inputs.py": 1,
    "agent_runtime/runtime_agent_preparation.py": 1,
    "routers/e2e_mcp_apps_helpers.py": 1,
    "services/agent_purge_cleanup.py": 1,
    "services/agent_purge_service.py": 1,
    "services/chat/attachments.py": 1,
    "services/conversation_run_worker.py": 1,
}
GATED_SITES = {
    "services/ag_ui_fork.py",
    "services/ag_ui_pending_checkpoint.py",
    "services/ag_ui_queue_branch.py",
    "services/chat/messages.py",
    "services/chat/transcript.py",
    "routers/conversation_transcript.py",
    "routers/conversation_pinned_summaries.py",
    "services/conversation_fork_input.py",
    "services/conversation_pending_interrupts.py",
    "services/conversation_resume_checkpoint_args.py",
    "services/conversation_branch_service.py",
    "services/chat/message_membership.py",
    "services/chat_quote_context.py",
    "services/chat_resource_context.py",
}
LOADED_GATED_SITES = {
    "routers/conversation_agent_protocol_state_snapshot.py",
    "services/ag_ui_historical_child_visibility.py",
    "services/ag_ui_read_branch.py",
    "services/ag_ui_snapshot_history.py",
    "services/ag_ui_tool_continuations.py",
    "services/conversation_protocol_history.py",
    "services/workflow_editor_conversation.py",
}


def _saver() -> object:
    return SAVER


@pytest.fixture
async def conversation_id() -> uuid.UUID:
    _run, _agent, conversation = await seed_runtime_run()
    return conversation.id


def _own() -> OrgContext:
    return OrgContext(org_id=TEST_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID)


async def test_own_conversation_returns_the_saver(conversation_id: uuid.UUID) -> None:
    async with TestSession() as db:
        saver = await conversation_checkpointer(str(conversation_id), _own(), db=db, saver=_saver)
    assert saver is SAVER


@pytest.mark.parametrize(
    "ctx",
    [
        SessionTenant(uuid.uuid4(), TEST_USER_ID),
        OrgContext(org_id=uuid.uuid4(), tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID),
        OrgContext(org_id=TEST_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=uuid.uuid4()),
    ],
    ids=["other-company", "other-organization", "other-owner"],
)
async def test_foreign_context_is_denied_before_the_pool(
    conversation_id: uuid.UUID, ctx: object
) -> None:
    calls: list[str] = []

    def saver() -> object:
        calls.append("pool")
        return SAVER

    async with TestSession() as db:
        with pytest.raises(NotFoundError):
            await conversation_checkpointer(str(conversation_id), ctx, db=db, saver=saver)  # type: ignore[arg-type]
    assert calls == []


async def test_what_a_run_ended_with_is_told_only_for_its_own_conversation(
    conversation_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        "app.agent_runtime.checkpointer.get_checkpointer", lambda: calls.append("pool")
    )
    ctx, run_id = SessionTenant(uuid.uuid4(), TEST_USER_ID), uuid.uuid4()
    async with TestSession() as db:
        with pytest.raises(NotFoundError):
            await run_branch_head(db, ctx, conversation_id, run_id, "point")
        with pytest.raises(NotFoundError):
            await run_answers(db, ctx, conversation_id, run_id, None)
    assert calls == []


@pytest.mark.parametrize(
    "thread_id", ["not-a-uuid", "00000000-0000-0000-0000-0000000000f6"], ids=["text", "missing"]
)
async def test_unknown_thread_is_the_same_404(thread_id: str) -> None:
    async with TestSession() as db:
        with pytest.raises(NotFoundError):
            await conversation_checkpointer(thread_id, _own(), db=db, saver=_saver)


async def test_company_only_scope_passes_for_its_own_conversation(
    conversation_id: uuid.UUID,
) -> None:
    async with TestSession() as db:
        assert (
            await conversation_checkpointer(
                str(conversation_id), SessionTenant(TEST_TENANT_ID), db=db, saver=_saver
            )
            is SAVER
        )


def _calls(name: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for rel, source in app_sources_with({name}):
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call):
                func = node.func
                callee = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                if callee == name:
                    found[rel] = found.get(rel, 0) + 1
    return found


def test_direct_checkpointer_reads_are_pinned() -> None:
    assert _calls("get_checkpointer") == UNGATED_CHECKPOINTER_SITES
    assert set(_calls("committed_thread")) == {"agent_runtime/own_history.py"}
    assert set(_calls("own_history")) == {"chat_recovery/fence.py", "services/moldy_platform.py"}


def test_conversation_reads_pass_the_gate() -> None:
    assert set(_calls("conversation_checkpointer")) >= GATED_SITES
    assert set(_calls("loaded_conversation_checkpointer")) >= LOADED_GATED_SITES
    assert set(_calls("builder_checkpointer")) == {
        "services/builder_legacy_history.py",
    }
    assert set(_calls("assistant_checkpointer")) == {"agent_runtime/assistant/assistant_agent.py"}
