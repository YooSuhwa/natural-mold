"""The tool information block's pin beside the step-up count, on real PostgreSQL (4-2).

Both are kept in the same run row's ``metadata_json``: the step-up count
(``scope_upgrade_attempts``, 3-3) and the pinned block (``tool_manifest_prompt``). Each
writer locks the row, reads the metadata again and changes only its own key, so neither
loses the other's. The step-up writer is paused inside its transaction, after its row
lock, while the first preparation pins the block; the pin waits for it
(``pg_blocking_pids``) and then keeps the count.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_auth_context
from app.agent_runtime.tool_manifest import pinned_tool_manifest
from app.config import settings
from app.database import SessionTenant
from app.models.conversation_run import ConversationRun
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration

BLOCK = "## 사용할 수 있는 도구\n- web_search: 웹을 검색합니다."
SERVER = "0f0f0f0f-aaaa-bbbb-cccc-0f0f0f0f0f0f"
_BOUND_SECONDS = 10


@pytest.mark.asyncio
async def test_the_pin_waits_for_the_step_up_writer_and_keeps_its_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions, engine = _postgres_session_factory()
    monkeypatch.setattr(settings, "tool_manifest_prompt_enabled", True)
    monkeypatch.setattr("app.database.async_session", sessions)
    monkeypatch.setattr(mcp_auth_context, "async_session", sessions)
    try:
        user_id, agent_id, conversation_id = await _seed_conversation(sessions)
        async with sessions() as db:
            run = ConversationRun(
                conversation_id=conversation_id,
                agent_id=agent_id,
                user_id=user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                source="chat",
                status="running",
                is_active=True,
                metadata_json={"recovery_runtime_digest_version": 2},
            )
            db.add(run)
            await db.commit()
            run_id = run.id

        locked, release, blocked = anyio.Event(), anyio.Event(), anyio.Event()
        holder: list[int] = []
        real = mcp_auth_context._stored_attempts

        async def paused(db: AsyncSession, row: ConversationRun) -> dict[str, Any]:
            holder.append(int(await db.scalar(text("SELECT pg_backend_pid()"))))
            locked.set()
            await release.wait()
            return await real(db, row)

        monkeypatch.setattr(mcp_auth_context, "_stored_attempts", paused)
        stored = mcp_auth_context._StoredRun(
            run_id, conversation_id, SessionTenant(TEST_TENANT_ID), SERVER
        )
        cfg = SimpleNamespace(thread_id=str(conversation_id), org_context=unit_context(user_id))
        pinned: list[str] = []

        async def pin() -> None:
            pinned.append(await pinned_tool_manifest(cfg, str(run_id), lambda: BLOCK))

        async def watch() -> None:
            async with sessions() as db:
                while True:
                    waiting = await db.scalar(
                        text(
                            "SELECT count(*) FROM pg_locks WHERE NOT granted"
                            " AND :holder = ANY(pg_blocking_pids(pid))"
                        ),
                        {"holder": holder[0]},
                    )
                    if waiting:
                        blocked.set()
                        return
                    await anyio.sleep(0.01)

        with anyio.fail_after(_BOUND_SECONDS):
            async with anyio.create_task_group() as group:
                group.start_soon(mcp_auth_context._record_attempts, stored, "post_message", 2)
                await locked.wait()
                group.start_soon(pin)
                group.start_soon(watch)
                await blocked.wait()
                assert pinned == []
                release.set()

        assert pinned == [BLOCK]
        async with sessions() as db:
            row = await db.get_one(ConversationRun, run_id, populate_existing=True)
            assert row.metadata_json == {
                "recovery_runtime_digest_version": 2,
                "scope_upgrade_attempts": {SERVER: {"post_message": 2}},
                "tool_manifest_prompt": BLOCK,
            }
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_stored_block_is_read_without_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A later preparation reads the pin and never builds one (``build`` is not called)."""
    sessions, engine = _postgres_session_factory()
    monkeypatch.setattr(settings, "tool_manifest_prompt_enabled", False)
    monkeypatch.setattr("app.database.async_session", sessions)
    try:
        user_id, agent_id, conversation_id = await _seed_conversation(sessions)
        async with sessions() as db:
            run = ConversationRun(
                conversation_id=conversation_id,
                agent_id=agent_id,
                user_id=user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                source="chat",
                status="running",
                is_active=True,
                metadata_json={"tool_manifest_prompt": BLOCK},
            )
            db.add(run)
            await db.commit()
            run_id = run.id
        cfg = SimpleNamespace(thread_id=str(conversation_id), org_context=unit_context(user_id))

        def never() -> str:
            raise AssertionError("a pinned run builds no block")

        assert await pinned_tool_manifest(cfg, str(run_id), never) == BLOCK
        assert await pinned_tool_manifest(cfg, str(uuid.uuid4()), never) == ""
    finally:
        await engine.dispose()
