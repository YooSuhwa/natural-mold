"""Publishing a sandbox's files holds the run against a concurrent cancel in PostgreSQL."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime.skill_sandbox import SkillSandboxError
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.models.conversation import Conversation
from app.models.conversation_artifact import ConversationArtifact
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.services import goal_sandbox_policy as policy
from app.services.goal_sandbox_artifacts import index_goal_outputs
from tests.authz.test_goal_sandbox_policy import BoundRun, bound, goal_tables
from tests.integration.test_conversation_queue_concurrency import _postgres_session_factory

__all__ = ["bound", "goal_tables"]
Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
async def sessions() -> AsyncIterator[Sessions]:
    maker, engine = _postgres_session_factory()
    try:
        yield maker
    finally:
        await engine.dispose()


@pytest.fixture
async def db(sessions: Sessions) -> AsyncIterator[AsyncSession]:
    async with sessions() as session:
        yield session


async def test_a_cancel_waits_for_the_save_and_blocks_the_next_one(
    db: AsyncSession, sessions: Sessions, bound: BoundRun, tmp_path: Path
) -> None:
    run = await db.get_one(ConversationRun, bound.run_id)
    run.execution_contract_version = 1
    fence = claim_run_owner(run, "worker")
    await db.commit()
    scope = await bound.resolve(db)
    assert scope is not None
    await db.commit()
    (tmp_path / "result.txt").write_bytes(b"done")
    manifest = {"result.txt": hashlib.sha256(b"done").hexdigest()}
    cancel = (
        update(ConversationRun)
        .where(ConversationRun.id == bound.run_id)
        .values(cancel_requested_at=utc_now_naive())
    )

    with run_fence_scope(fence):
        assert await bound.resolve(db, in_flight=scope) == scope
        async with sessions() as other:
            with pytest.raises(DBAPIError, match="could not obtain lock"):
                await other.execute(
                    select(ConversationRun.id)
                    .where(ConversationRun.id == bound.run_id)
                    .with_for_update(nowait=True, key_share=True)
                )
        await index_goal_outputs(
            db, scope=scope, run_id=bound.run_id, directory=tmp_path, manifest=manifest
        )
        await db.commit()
        async with sessions() as other:
            await other.execute(cancel)
            await other.commit()
        with pytest.raises(SkillSandboxError):
            await bound.resolve(db, in_flight=scope)
        await db.rollback()

    saved = await db.scalars(
        select(ConversationArtifact.logical_path).where(
            ConversationArtifact.conversation_id == scope.conversation_id
        )
    )
    assert saved.all() == ["result.txt"]


@pytest.mark.parametrize(
    "change", [{"cancel_requested_at": utc_now_naive()}, {"runtime_policy_hash": "c" * 64}]
)
async def test_a_change_made_just_before_the_lock_blocks_the_save(
    db: AsyncSession,
    sessions: Sessions,
    bound: BoundRun,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, object],
) -> None:
    """The recheck has already read the run once when the other session commits."""
    scope = await bound.resolve(db)
    assert scope is not None
    await db.commit()
    lock_conversation = policy._conversation

    async def change_then_lock(
        db: AsyncSession, actor: OrgContext, agent_id: UUID, conversation_id: UUID
    ) -> Conversation:
        async with sessions() as other:
            await other.execute(
                update(ConversationRun).where(ConversationRun.id == bound.run_id).values(**change)
            )
            await other.commit()
        return await lock_conversation(db, actor, agent_id, conversation_id)

    monkeypatch.setattr(policy, "_conversation", change_then_lock)
    with pytest.raises(SkillSandboxError):
        await bound.resolve(db, in_flight=scope)
