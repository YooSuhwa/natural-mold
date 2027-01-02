"""A prepared run reads its own main chat from the shared saver, and nothing else of it."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, NamedTuple

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver, empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime import checkpointer
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer, deferred_saver
from app.agent_runtime.own_history import own_history
from app.agent_runtime.runtime_hydration_guard import HydrationDeniedError, post_marker_execution
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.database import SessionTenant
from app.exceptions import NotFoundError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_state import transition_run
from tests.authz.agent_execution_runtime_fixture import seed_runtime_run
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession

OWN = unit_context(TEST_USER_ID)


class Chats(NamedTuple):
    fence: RunFence
    own: str
    other: str


def _root(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}


@pytest.fixture
async def chats(monkeypatch: pytest.MonkeyPatch) -> Chats:
    """A running chat and another one of the same person, both with a checkpoint."""
    seeded, agent, conversation = await seed_runtime_run()
    async with TestSession() as db:
        other = Conversation(
            agent_id=agent.id,
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_name_snapshot=agent.name,
            title="다른 대화",
            last_activity_at=datetime.now(UTC),
        )
        db.add(other)
        run = await db.get_one(ConversationRun, seeded.id)
        await transition_run(db, run, "running", worker_instance_id="own-history")
        fence = claim_run_owner(run, "own-history")
        await db.commit()
        threads = str(conversation.id), str(other.id)
    saver = InMemorySaver()
    for thread_id in threads:
        await saver.aput(_root(thread_id), empty_checkpoint(), {}, {})
    monkeypatch.setattr(checkpointer, "_checkpointer", saver)
    return Chats(fence, *threads)


@contextmanager
def _prepared(fence: RunFence | None, lease: uuid.UUID) -> Iterator[None]:
    with run_fence_scope(fence), post_marker_execution(str(lease)):
        yield


async def _open(thread_id: str, ctx: Any = OWN, **saver: Any) -> Any:
    async with TestSession() as db:
        return await conversation_checkpointer(thread_id, ctx, db=db, **saver)


async def test_a_prepared_run_reads_its_own_chat_and_cannot_write_it(chats: Chats) -> None:
    with _prepared(chats.fence, chats.fence.run_id), own_history():
        history = await _open(chats.own)
        later = (await _open(chats.own, saver=deferred_saver))()
    for reader in (history, later):
        assert await reader.aget_tuple(_root(chats.own))
        assert [row async for row in reader.alist(_root(chats.own))]
    with pytest.raises(HydrationDeniedError):
        await history.aget_tuple(_root(chats.other))
    with pytest.raises(HydrationDeniedError):
        history.alist(None)
    for name in ("put", "put_writes", "delete_thread", "copy_thread", "prune", "delete_for_runs"):
        assert hasattr(BaseCheckpointSaver, f"a{name}")
        assert not hasattr(history, name) and not hasattr(history, f"a{name}")


@pytest.mark.parametrize(
    "other", ["chat", "context", "caller", "run", "no run"], ids=lambda other: f"another-{other}"
)
async def test_the_rest_of_the_saver_stays_closed(chats: Chats, other: str) -> None:
    fence = None if other == "no run" else chats.fence
    lease = uuid.uuid4() if other == "run" else chats.fence.run_id
    reading = nullcontext() if other == "caller" else own_history()
    ctx = SessionTenant(TEST_TENANT_ID) if other == "context" else OWN
    with _prepared(fence, lease), reading, pytest.raises(HydrationDeniedError):
        await _open(chats.other if other == "chat" else chats.own, ctx)


@pytest.mark.parametrize("fails", [False, True], ids=["read", "failed read"])
async def test_the_chat_closes_again_after_the_read(chats: Chats, fails: bool) -> None:
    with _prepared(chats.fence, chats.fence.run_id):
        with suppress(LookupError), own_history():
            assert await _open(chats.own)
            if fails:
                raise LookupError
        with pytest.raises(HydrationDeniedError):
            await _open(chats.own)


async def test_a_direct_read_of_the_saver_stays_closed(chats: Chats) -> None:
    with _prepared(chats.fence, chats.fence.run_id), own_history():
        with pytest.raises(HydrationDeniedError):
            checkpointer.get_checkpointer()
        with pytest.raises(HydrationDeniedError):
            await _open(chats.own, saver=checkpointer.get_checkpointer)


@pytest.mark.parametrize("other", ["tenant_id", "org_id", "user_id"])
async def test_the_company_and_owner_are_checked_first(chats: Chats, other: str) -> None:
    ctx = replace(OWN, **{other: uuid.uuid4()})
    with (
        _prepared(chats.fence, chats.fence.run_id),
        own_history(),
        pytest.raises(NotFoundError),
    ):
        await _open(chats.own, ctx)
