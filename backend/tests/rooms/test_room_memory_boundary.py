"""The same requester's private memory and room work have separate read/write boundaries."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import runtime_config
from app.agent_runtime.prepared_run_input_builder import _freeze_agents_md
from app.agent_runtime.runtime.memory_context import load_memory_context_in, memory_write_policy_in
from app.agent_runtime.runtime.placed_context import PlacedRecall
from app.agent_runtime.runtime.shared_memo import memo_proposals_enabled
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_snapshot_catalog import SnapshotCatalogBuilder
from app.agent_runtime.tools.memory import build_memory_tools
from app.authz import runtime
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzMode, AuthzService
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.memory import AgentMemorySettings, MemoryProposal, MemoryRecord, UserMemorySettings
from app.schemas.memory import MemoryProposalCreate, MemoryRecordCreate
from app.services import memory_consolidation, memory_service, memory_writes
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_memory_consolidation import _record
from tests.test_memory_run_paths import _run


@pytest.mark.parametrize(
    ("mode", "memo_on", "framed", "mounted"),
    [
        ("legacy", False, False, True),
        ("shadow", True, False, True),
        ("enforce", False, False, False),
        ("enforce", True, True, False),
    ],
)
async def test_room_memory_on_normal_and_prepared_paths(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: AuthzMode,
    memo_on: bool,
    framed: bool,
    mounted: bool,
) -> None:
    rows = await seed_unit_room_execution(db)
    scope = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    cfg = AgentConfig(
        org_context=scope,
        agent_id=str(rows.agent.id),
        user_id=str(scope.user_id),
        provider="openai",
        model_name="test",
        base_url=None,
        api_key=None,
        system_prompt="Test",
        tools_config=[],
        thread_id=str(scope.conversation_id),
        memory_run_id=str(rows.run.id),
    )
    db.add_all(
        [
            UserMemorySettings(user_id=scope.user_id, memory_write_policy="auto"),
            AgentMemorySettings(agent_id=rows.agent.id, shared_memo_enabled=memo_on),
        ]
    )
    await db.commit()
    monkeypatch.setattr(runtime, "_current", AuthzService(FakeAuthz(), mode=mode))
    monkeypatch.setattr(runtime_config, "_DATA_DIR", tmp_path)
    monkeypatch.setattr("app.database.async_session", TestSession)
    memo_path = tmp_path / "agents" / str(rows.agent.id) / "AGENTS.md"
    memo_path.parent.mkdir(parents=True)
    memo_path.write_text("owner-approved-shared-note", encoding="utf-8")
    other = tmp_path / "agents" / str(uuid4()) / "AGENTS.md"
    other.parent.mkdir(parents=True)
    other.write_text("other-agent-note", encoding="utf-8")

    private = replace(cfg, org_context=rows.actor)
    assert await memory_write_policy_in(private, db, is_trigger_mode=False) == "auto"
    lookup = AsyncMock(wraps=memory_service.resolve_effective_policy)
    monkeypatch.setattr(memory_service, "resolve_effective_policy", lookup)
    for session in (None, db):
        cfg.memory_recall_block = "private-autorecall"
        cfg.memory_recalls_placed = (PlacedRecall("q1", "2026-12-28", ()),)
        cfg.memory_search_scopes = "both"
        cfg.recalled_memories = [{"content": "private-event"}]
        prompt, briefs = await load_memory_context_in(cfg, session)
        assert briefs == [] and cfg.memory_search_scopes is None
        assert cfg.memory_recall_block is None and cfg.recalled_memories is None
        assert cfg.memory_recalls_placed == ()
        assert ("<shared_agent_notes>" in prompt) is framed
        assert ("owner-approved-shared-note" in prompt) is framed
        assert "other-agent-note" not in prompt and "private-" not in prompt
        assert await memory_write_policy_in(cfg, session, is_trigger_mode=False) == "off"
        assert not await memo_proposals_enabled(cfg, session)
    lookup.assert_not_awaited()
    catalog = SnapshotCatalogBuilder()
    assert bool(_freeze_agents_md(cfg, tmp_path, catalog)) is mounted
    entries = catalog.build().entries
    assert set(entries) == ({f"/agents/{rows.agent.id}/AGENTS.md"} if mounted else set())
    assert all(entry.content == b"owner-approved-shared-note" for entry in entries.values())
    if framed:
        memo_path.unlink()
        memo_path.symlink_to(other)
        assert await load_memory_context_in(cfg, db) == ("", [])
    assert (
        build_memory_tools(
            context=scope,
            agent_id=cfg.agent_id,
            conversation_id=cfg.thread_id,
            is_trigger_mode=False,
            agent_memo_proposals=True,
            run_path="chat",
        )
        == []
    )
    result = await memory_writes.write_memory(
        db,
        context=scope,
        write=memory_writes.MemoryWrite(
            scope="user",
            content="room-only",
            run_path="chat",
        ),
    )
    assert result.kind == "rejected"
    assert (
        await memory_service.search_memories(
            db, context=scope, queries=["private"], scopes="both", agent_id=rows.agent.id
        )
        == []
    )
    assert await db.scalar(select(func.count()).select_from(MemoryRecord)) == 0
    assert await db.scalar(select(func.count()).select_from(MemoryProposal)) == 0


async def test_same_owner_private_records_reject_room_provenance_and_excerpt(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    actor = rows.actor
    with pytest.raises(AppError) as record_denied:
        await memory_service.create_memory_record(
            db,
            context=actor,
            payload=MemoryRecordCreate(
                scope="user",
                content="room-derived",
                source_conversation_id=rows.conversation.id,
            ),
        )
    with pytest.raises(AppError) as proposal_denied:
        await memory_service.create_memory_proposal(
            db,
            context=actor,
            payload=MemoryProposalCreate(
                scope="user",
                content="room-proposed",
                conversation_id=rows.conversation.id,
            ),
        )
    assert record_denied.value.status == proposal_denied.value.status == 404
    assert await db.scalar(select(func.count()).select_from(MemoryRecord)) == 0
    assert await db.scalar(select(func.count()).select_from(MemoryProposal)) == 0
    private = Conversation(
        agent_id=rows.agent.id,
        user_id=actor.user_id,
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
        agent_name_snapshot=rows.agent.name,
        last_activity_at=rows.conversation.last_activity_at,
    )
    db.add(private)
    await db.flush()
    private_run = _run(private.id, rows.agent.id, "CHAT")
    private_run.input_preview = "private input preview"
    rows.run.input_preview = "room input preview"
    db.add_all(
        [
            private_run,
            _record("mine", source_run_id=str(private_run.id)),
            _record("opaque room run reference", source_run_id=str(rows.run.id)),
            _record("legacy record with room source", source_conversation_id=rows.conversation.id),
        ]
    )
    await db.commit()
    with pytest.raises(AppError) as duplicate_denied:
        await memory_writes.write_memory(
            db,
            context=actor,
            write=memory_writes.MemoryWrite(
                scope="user",
                content="mine",
                conversation_id=rows.conversation.id,
            ),
        )
    assert duplicate_denied.value.status == 404
    inputs = await memory_consolidation.gather(db, actor, None)
    assert {record.content for record in inputs.records.values()} == {
        "mine",
        "opaque room run reference",
    }
    assert list(inputs.excerpts.values()) == ["private input preview"]
    unlinked = await memory_writes.write_memory(
        db,
        context=actor,
        write=memory_writes.MemoryWrite(scope="user", content="legacy record with room source"),
    )
    assert unlinked.kind == "saved"
    assert unlinked.record is not None and unlinked.record.source_conversation_id is None
