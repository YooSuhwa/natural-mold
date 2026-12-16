"""A launched chat the run executor fails for its connection waits for the server's retry
(2-3), as a failed launch does.

The queue launch resolved the run's tools; the executor resolves them again when it
starts (1-5, 1-A9). A required per-user tool whose binding is gone by then fails the
start on both executor routes: the prepared lease's own resolution
(``PreparedStartError``) and the legacy graph preparation. The failing transition keeps
the card and opens the ``retry`` wait of the run's claimed input, which holds the queue
behind it.

Tool resolution is real (planner, credential resolver, ``build_tools_config``); only the
LLM keys, the lease model / MCP discovery and, on the legacy route, the executor stream
are stubbed (the P4 harness).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.agent_runtime.runtime import connection_guard_items as guard_items
from app.authz.org_context import OrgContext
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.models.conversation_run import utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.organization import OrganizationMember, TenantMember
from app.models.tool_connection_wait import ToolConnectionWait
from app.models.user import User
from app.services import conversation_run_queue_service
from app.services import conversation_stream_service as stream_service
from tests.authz import prepared_entry_testkit as ekit
from tests.conftest import TestSession
from tests.legacy_chat_fixture import opt_out_of_chat_gate
from tests.test_connection_card_prepared_start_p4 import (
    PAYLOAD,
    _claimed_input,
    _harness,
    _unbound_required_tool,
)
from tests.test_tool_connection_wait_outcomes_p9 import notices  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)


async def _waits(conversation_id: UUID) -> list[ToolConnectionWait]:
    async with TestSession() as db:
        return list(
            await db.scalars(
                select(ToolConnectionWait).where(
                    ToolConnectionWait.conversation_id == conversation_id
                )
            )
        )


async def _later_input(conversation_id: UUID, context: OrgContext) -> UUID:
    async with TestSession() as db:
        later = await conversation_run_queue_service.enqueue_input(
            db,
            conversation_id=conversation_id,
            context=context,
            client_request_id="turn-2",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "and then this"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        await db.commit()
        return later.id


@pytest.mark.parametrize("route", ["prepared_lease", "legacy"])
async def test_an_executor_start_failing_for_its_connection_opens_the_retry_wait(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """2-3 at the executor (1-5): the run fails with its connection kept, the claimed input
    stays claimed, and the same transition opens its ``retry`` wait, due now; the input
    queued behind it is not claimed."""
    harness = await _harness(db, tmp_path, monkeypatch)
    await db.execute(opt_out_of_chat_gate(harness.seeded.graph.context.tenant_id))
    await db.commit()
    seeded = harness.seeded
    conversation_id, context = seeded.request.conversation_id, seeded.graph.context
    executor: Any = execute_agent_stream_langgraph
    if route == "legacy":
        monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)

        async def preparing(cfg: Any, payload: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
            async with TestSession() as session:
                await stream_service.resolve_agent_context(
                    session, conversation_id, seeded.user, context=context
                )
            yield ""

        executor = preparing
    cfg = await ekit.entry_cfg(harness)
    await _unbound_required_tool(harness)
    input_id = await _claimed_input(harness)
    later_id = await _later_input(conversation_id, context)
    started = utc_now_naive()

    row = await ekit.run_through_worker(harness, seeded.run_id, cfg, PAYLOAD, executor)

    assert (row.status, row.error_code) == ("failed", "credential_binding_required")
    stored = (row.metadata_json or {})[requirements.CONNECTION_KEY]
    [wait] = await _waits(conversation_id)
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "retry",
        "verifying",
        input_id,
        row.id,
    )
    assert (wait.user_id, wait.org_id, wait.tenant_id) == (
        context.user_id,
        context.org_id,
        context.tenant_id,
    )
    assert started - timedelta(seconds=1) <= wait.available_at <= utc_now_naive()
    assert wait.requirements == stored
    async with TestSession() as session:
        assert (await session.get_one(ConversationRunInput, input_id)).status == "claimed"
        claimed = await conversation_run_queue_service.claim_next_input(
            session, conversation_id=conversation_id, context=context
        )
        assert claimed is None
        assert (await session.get_one(ConversationRunInput, later_id)).status == "pending"


async def test_with_the_wait_flag_off_the_executor_failure_keeps_the_card_only(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rollout: the stage-1 card without a wait."""
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    harness = await _harness(db, tmp_path, monkeypatch)
    await db.execute(opt_out_of_chat_gate(harness.seeded.graph.context.tenant_id))
    await db.commit()
    cfg = await ekit.entry_cfg(harness)
    await _unbound_required_tool(harness)
    await _claimed_input(harness)

    row = await ekit.run_through_worker(
        harness, harness.seeded.run_id, cfg, PAYLOAD, execute_agent_stream_langgraph
    )

    assert (row.status, row.error_code) == ("failed", "credential_binding_required")
    assert requirements.CONNECTION_KEY in (row.metadata_json or {})
    assert await _waits(harness.seeded.request.conversation_id) == []


async def _owners_unusable_account(context: OrgContext) -> tuple[UUID, UUID]:
    """Another member of the caller's company and organization, and the shared account
    of theirs that can no longer be used."""
    async with TestSession() as db:
        owner = User(email=f"owner-{uuid4().hex}@example.com", name="Owner", is_active=True)
        db.add(owner)
        await db.flush()
        db.add(TenantMember(tenant_id=context.tenant_id, user_id=owner.id))
        db.add(
            OrganizationMember(org_id=context.org_id, tenant_id=context.tenant_id, user_id=owner.id)
        )
        shared = Credential(
            user_id=owner.id,
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            scope="personal",
            definition_key="http_bearer",
            name="CRM key",
            data_encrypted="x",
            key_id="k1",
            status="disabled",
        )
        db.add(shared)
        await db.commit()
        return owner.id, shared.id


async def test_an_owner_repair_executor_failure_tells_the_owner_after_the_commit(
    concurrent_sqlite_sessions: None,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notices: list[set[str]],  # noqa: F811
) -> None:
    """2-6 at the executor: the retry wait the failing transition opens for the owner's
    unusable shared account tells the owner once, after the transition has committed, and
    marks the requirement ``owner_notified``. The sessions have their own SQLite
    transactions, so what the notice sees is what was committed."""
    harness = await _harness(db, tmp_path, monkeypatch)
    await db.execute(opt_out_of_chat_gate(harness.seeded.graph.context.tenant_id))
    await db.commit()
    seeded = harness.seeded
    conversation_id, context = seeded.request.conversation_id, seeded.graph.context
    cfg = await ekit.entry_cfg(harness)
    tool = await _unbound_required_tool(harness)
    tool_id, tool_name = tool.id, tool.name
    owner, shared = await _owners_unusable_account(context)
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
                credential_id=shared,
                credential_user_id=owner,
                definition_key="http_bearer",
                requester_user_id=context.user_id,
            ),
        )

    monkeypatch.setattr(run_resolution.RunCredentialResolver, "credential_for", owners_account)
    committed: list[list[tuple[str, str]]] = []
    notify = guard_items.owner_needed

    async def seen_after_the_commit(items: Any, tenants: Any) -> Any:
        committed.append(
            [(wait.target_kind, wait.status) for wait in await _waits(conversation_id)]
        )
        return await notify(items, tenants)

    monkeypatch.setattr(guard_items, "owner_needed", seen_after_the_commit)
    input_id = await _claimed_input(harness)

    row = await ekit.run_through_worker(
        harness, seeded.run_id, cfg, PAYLOAD, execute_agent_stream_langgraph
    )

    assert row.status == "failed"
    [wait] = await _waits(conversation_id)
    assert (wait.target_kind, wait.input_id, wait.source_run_id) == ("retry", input_id, row.id)
    assert [(item["reason"], item["connect"]["owner_notified"]) for item in wait.requirements] == [
        ("owner_repair", True)
    ]
    assert notices == [{str(shared)}]
    assert committed == [[("retry", "verifying")]]


@pytest.mark.usefixtures("automatic_web_protection")
async def test_default_protection_prevents_automatic_replay_of_failed_executor_input(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = await _harness(db, tmp_path, monkeypatch)
    seeded = harness.seeded
    cfg = await ekit.entry_cfg(harness)
    await _unbound_required_tool(harness)
    await _claimed_input(harness)
    row = await ekit.run_through_worker(
        harness, seeded.run_id, cfg, PAYLOAD, execute_agent_stream_langgraph
    )
    assert row.status == "failed"
    assert await _waits(seeded.request.conversation_id) == []
