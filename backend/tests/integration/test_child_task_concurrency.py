"""Parent-bound child instructions serialize with concurrent chat actions in PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.org_context import OrgContext
from app.child_tasks import persistence as runtime
from app.child_tasks.errors import ChildTaskStopped
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation_child_task import ConversationChildInstruction
from app.models.conversation_run import ConversationRun
from app.schemas.conversation_child_task import ChildInstructionCreate
from app.services import child_tasks_api as api
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from tests.authz.execution_gateway_testkit import seed_graph
from tests.feature_setting_helpers import enable_child_instructions
from tests.integration.test_conversation_queue_concurrency import _postgres_session_factory


class _RunScope(TypedDict):
    context: OrgContext
    run_id: UUID


class _ChildScope(_RunScope):
    child_id: UUID


@dataclass(frozen=True)
class Children:
    sessions: async_sessionmaker[AsyncSession]
    context: OrgContext
    conversation_id: UUID
    run_id: UUID
    agent_id: UUID
    child_agent_id: UUID
    first: UUID
    second: UUID


async def _accept(
    db: AsyncSession,
    context: OrgContext,
    agent_id: UUID,
    conversation_id: UUID,
    parent_run_id: UUID | None = None,
) -> UUID:
    request = OwnedExecutionRequest(
        root_agent_id=agent_id,
        conversation_id=conversation_id,
        context=context,
        source="chat",
        input_preview="resume approved" if parent_run_id else "research",
        run_source="resume" if parent_run_id else "chat",
        parent_run_id=parent_run_id,
        interrupt_id="approval" if parent_run_id else None,
    )
    accepted = await admit_chat_execution(db, request)
    run = await db.get(ConversationRun, accepted.run_id)
    assert run is not None
    await transition_run(db, run, "running")
    await db.commit()
    return run.id


@pytest.fixture
async def children(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Children]:
    enable_child_instructions(monkeypatch, True)
    sessions, engine = _postgres_session_factory()
    try:
        async with sessions() as db:
            graph = await seed_graph(db, conversations=1)
            context, conversation_id = graph.context, graph.conversation_ids[0]
            agent = await db.get(Agent, graph.agent_id)
            assert agent is not None
            target = Agent(
                name="Research",
                user_id=context.user_id,
                org_id=context.org_id,
                tenant_id=context.tenant_id,
                model_id=agent.model_id,
                system_prompt="Research.",
            )
            db.add(target)
            await db.flush()
            db.add(
                AgentSubAgentLink(
                    parent_agent_id=agent.id, sub_agent_id=target.id, delegated_by=context.user_id
                )
            )
            await db.commit()
            run_id = await _accept(db, context, agent.id, conversation_id)
            ids: list[UUID] = []
            for call in ("first", "second"):
                child_id = await runtime.begin_child_task(
                    db,
                    context=context,
                    conversation_id=conversation_id,
                    run_id=run_id,
                    tool_call_id=call,
                    child_agent_id=target.id,
                    role="research",
                    checkpoint_ns=f"tools:{call}",
                )
                assert child_id is not None
                ids.append(child_id)
                await db.commit()
            yield Children(sessions, context, conversation_id, run_id, agent.id, target.id, *ids)
    finally:
        await engine.dispose()


async def _send(children: Children, child_id: UUID, key: str = "one-request") -> UUID:
    async with children.sessions() as db:
        view = await api.instruct_child(
            db,
            children.conversation_id,
            child_id,
            children.context,
            ChildInstructionCreate(client_request_id=key, text="국내 기업으로 좁혀줘"),
        )
    return next(item.id for item in view.instructions if item.client_request_id == key)


async def test_concurrent_duplicates_deliver_once_to_the_target(children: Children) -> None:
    results = await asyncio.gather(*(_send(children, children.first) for _ in range(4)))
    assert len(set(results)) == 1
    receipt_id = results[0]
    async with children.sessions() as db:
        args: _RunScope = {"context": children.context, "run_id": children.run_id}
        assert not await runtime.next_child_instructions(db, child_id=children.second, **args)
        await db.commit()
        assert await runtime.next_child_instructions(db, child_id=children.first, **args) == [
            (receipt_id, "국내 기업으로 좁혀줘", True)
        ]
        await runtime.confirm_child_instructions(
            db, child_id=children.first, ids={receipt_id}, checkpoint_id="verified-first", **args
        )
        await db.commit()
        assert not await runtime.next_child_instructions(db, child_id=children.first, **args)


async def _wait_for_database_lock(holder: AsyncSession, contender_pid: int) -> None:
    async with asyncio.timeout(15):
        while True:
            if await holder.scalar(
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                {"pid": contender_pid},
            ):
                return
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("cancel_first", [True, False])
async def test_cancel_and_checkpoint_serialize_without_changing_sibling(
    children: Children,
    cancel_first: bool,
) -> None:
    receipt_id = await _send(children, children.first)
    sibling_receipt_id = await _send(children, children.second)
    args: _ChildScope = {
        "context": children.context,
        "run_id": children.run_id,
        "child_id": children.first,
    }
    async with children.sessions() as db:
        assert len(await runtime.next_child_instructions(db, **args)) == 1
        await db.commit()

    async def confirm(db: AsyncSession) -> None:
        await runtime.confirm_child_instructions(
            db, ids={receipt_id}, checkpoint_id="verified", **args
        )
        await db.commit()

    async def cancel(db: AsyncSession) -> None:
        await api.cancel_child(db, children.conversation_id, children.first, children.context)

    async with children.sessions() as holder, children.sessions() as contender:
        contender_pid = int((await contender.execute(text("SELECT pg_backend_pid()"))).scalar_one())
        if cancel_first:
            await runtime.set_child_task_status(holder, status="cancelled", **args)
            pending = asyncio.create_task(confirm(contender))
            expected = "review_required"
        else:
            await runtime.confirm_child_instructions(
                holder, ids={receipt_id}, checkpoint_id="first", **args
            )
            pending = asyncio.create_task(cancel(contender))
            expected = "applied"
        try:
            await _wait_for_database_lock(holder, contender_pid)
            await holder.commit()
            if cancel_first:
                with pytest.raises(ChildTaskStopped) as stopped:
                    await pending
                assert stopped.value.reason == "cancelled"
            else:
                await pending
        finally:
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    async with children.sessions() as db:
        statuses = dict(
            (
                await db.execute(
                    select(
                        ConversationChildInstruction.id, ConversationChildInstruction.status
                    ).where(ConversationChildInstruction.id.in_([receipt_id, sibling_receipt_id]))
                )
            )
            .tuples()
            .all()
        )
    assert statuses == {receipt_id: expected, sibling_receipt_id: "pending"}


async def test_resumed_child_rejects_worker_from_interrupted_parent(children: Children) -> None:
    async with children.sessions() as db:
        await runtime.set_child_task_status(
            db,
            context=children.context,
            child_id=children.first,
            run_id=children.run_id,
            status="awaiting_approval",
        )
        await db.commit()
        run = await db.get(ConversationRun, children.run_id, with_for_update=True)
        assert run is not None
        await transition_run(db, run, "interrupted", interrupt_id="approval")
        await db.commit()
    receipt = await _send(children, children.first)
    async with children.sessions() as db:
        resumed = await _accept(
            db, children.context, children.agent_id, children.conversation_id, children.run_id
        )
        assert (
            await runtime.begin_child_task(
                db,
                context=children.context,
                conversation_id=children.conversation_id,
                run_id=resumed,
                tool_call_id="first",
                child_agent_id=children.child_agent_id,
                role="research",
                checkpoint_ns="tools:first",
            )
            == children.first
        )
        await db.commit()
        with pytest.raises(ChildTaskStopped):
            await runtime.confirm_child_instructions(
                db,
                context=children.context,
                run_id=children.run_id,
                child_id=children.first,
                ids={receipt},
                checkpoint_id="stale",
            )
        await db.rollback()
        assert await runtime.next_child_instructions(
            db, context=children.context, run_id=resumed, child_id=children.first
        ) == [(receipt, "국내 기업으로 좁혀줘", True)]


async def test_parent_close_fences_late_instructions_and_settles_both_children(
    children: Children,
) -> None:
    pending_id = await _send(children, children.first)
    attempted_id = await _send(children, children.second)
    async with children.sessions() as holder, children.sessions() as contender:
        await runtime.next_child_instructions(
            holder, context=children.context, child_id=children.second, run_id=children.run_id
        )
        await holder.commit()
        contender_pid = int((await contender.execute(text("SELECT pg_backend_pid()"))).scalar_one())
        run = await holder.get(ConversationRun, children.run_id, with_for_update=True)
        assert run is not None
        await transition_run(holder, run, "completed")
        late = asyncio.create_task(
            api.instruct_child(
                contender,
                children.conversation_id,
                children.first,
                children.context,
                ChildInstructionCreate(client_request_id="late", text="추가 지시"),
            )
        )
        try:
            await _wait_for_database_lock(holder, contender_pid)
            await holder.commit()
            with pytest.raises(ConflictError) as rejected:
                await late
            assert rejected.value.code == "CHILD_TASK_CLOSED"
        finally:
            if not late.done():
                late.cancel()
                await asyncio.gather(late, return_exceptions=True)
    async with children.sessions() as db:
        page = await api.list_child_tasks(db, children.conversation_id, children.context)
        assert page.enabled and page.next_offset is None
        views = page.items
        assert len(views) == 2 and all(row.status == "cancelled" for row in views)
        statuses = {receipt.id: receipt.status for row in views for receipt in row.instructions}
        assert statuses == {pending_id: "cancelled", attempted_id: "review_required"}


async def test_approval_resume_cannot_add_child_control_to_untracked_run(
    children: Children,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with children.sessions() as db:
        current = await db.get(ConversationRun, children.run_id, with_for_update=True)
        assert current is not None
        await transition_run(db, current, "completed")
        await db.commit()

        enable_child_instructions(monkeypatch, False)
        untracked_id = await _accept(
            db, children.context, children.agent_id, children.conversation_id
        )
        untracked = await db.get(ConversationRun, untracked_id, with_for_update=True)
        assert untracked is not None
        await transition_run(db, untracked, "interrupted", interrupt_id="approval")
        await db.commit()

        enable_child_instructions(monkeypatch, True)
        resumed_id = await _accept(
            db, children.context, children.agent_id, children.conversation_id, untracked_id
        )
        for run_id in (untracked_id, resumed_id):
            modes = (
                await db.scalars(
                    select(ConversationRunAgent.identity_mode_at_accept).where(
                        ConversationRunAgent.run_id == run_id
                    )
                )
            ).all()
            assert modes == [None, None]
        assert (
            await runtime.begin_child_task(
                db,
                context=children.context,
                conversation_id=children.conversation_id,
                run_id=resumed_id,
                tool_call_id="untracked",
                child_agent_id=children.child_agent_id,
                role="research",
                checkpoint_ns="tools:untracked",
            )
            is None
        )
        await db.commit()
        page = await api.list_child_tasks(db, children.conversation_id, children.context)
        assert all(item.run_id not in {untracked_id, resumed_id} for item in page.items)


async def test_child_access_check_and_owned_event_insert_lock_conversation_first(
    children: Children, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner, run_fence_scope
    from app.models.conversation import Conversation
    from app.services import conversation_stream_service
    from app.services.conversation_stream_persistence import build_persist_callback

    async with children.sessions() as holder, children.sessions() as writer:
        parent = await holder.get(ConversationRun, children.run_id, with_for_update=True)
        assert parent is not None
        old = claim_run_owner(parent, "old")
        await holder.commit()
        await holder.get(Conversation, children.conversation_id, with_for_update=True)
        pid = await writer.scalar(text("select pg_backend_pid()"))
        assert pid
        monkeypatch.setattr(conversation_stream_service, "async_session", lambda: writer)
        persist = build_persist_callback(
            children.conversation_id, str(children.run_id), tenant=children.context
        )
        with run_fence_scope(old):
            pending = asyncio.ensure_future(persist([{"id": "first"}]))
            try:
                await _wait_for_database_lock(holder, pid)
                await holder.refresh(parent, with_for_update={"nowait": True})
            finally:
                await holder.rollback()
                await pending
        await holder.refresh(parent, with_for_update=True)
        assert parent.last_event_id == "first"
        current = claim_run_owner(parent, "new")
        await holder.commit()
        args = {"context": children.context, "child_id": children.first, "run_id": children.run_id}
        with run_fence_scope(current):
            await runtime.set_child_task_status(
                holder, **args, status="completed", result="verified"
            )
            await holder.commit()
        with run_fence_scope(old), pytest.raises(RunOwnershipLost):
            await runtime.set_child_task_status(holder, **args, status="failed", result="late")
        await holder.rollback()
        with run_fence_scope(old), pytest.raises(RunOwnershipLost):
            await persist([{"id": "late"}])
        await holder.refresh(parent)
        assert parent.last_event_id == "first"
        page = await api.list_child_tasks(holder, children.conversation_id, children.context)
        assert next(task for task in page.items if task.id == children.first).status == "completed"


async def test_terminal_event_and_child_panel_lock_conversation_first(
    children: Children, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.run_metrics import RunMetricsAccumulator
    from app.chat_recovery.fence import claim_run_owner, run_fence_scope
    from app.models.conversation import Conversation
    from app.services import conversation_run_transitions as transitions

    async with children.sessions() as holder, children.sessions() as writer:
        parent = await holder.get(ConversationRun, children.run_id, with_for_update=True)
        assert parent is not None
        owner = claim_run_owner(parent, "worker")
        await holder.commit()
        await holder.get(Conversation, children.conversation_id, with_for_update=True)
        pid = await writer.scalar(text("select pg_backend_pid()"))
        assert pid
        monkeypatch.setattr(transitions, "_tenant_session", lambda scope: writer)
        with run_fence_scope(owner):
            pending = asyncio.create_task(
                transitions._transition(
                    children.run_id,
                    "completed",
                    tenant=children.context,
                    model_name="test",
                    run_metrics=RunMetricsAccumulator(started_at=None),
                    terminal_event_for_status=lambda status: {
                        "id": "end",
                        "event": "message_end",
                        "data": {"status": status},
                    },
                )
            )
            try:
                await _wait_for_database_lock(holder, pid)
                await holder.refresh(parent, with_for_update={"nowait": True})
            finally:
                await holder.rollback()
                _, status = await pending
        assert status == "completed"
        await holder.refresh(parent)
        assert parent.last_event_id == "end"


async def test_a_new_file_and_child_authorization_lock_conversation_first(
    children: Children, tmp_path: Path
) -> None:
    from app.chat_recovery.fence import claim_run_owner, run_fence_scope
    from app.models.conversation import Conversation
    from app.models.conversation_artifact import ConversationArtifact
    from app.services.artifact_storage import LocalArtifactStorageBackend
    from app.services.artifacts.recorder import ArtifactDeltaRecorder, ArtifactRuntimeContext

    async with children.sessions() as holder, children.sessions() as writer:
        parent = await holder.get(ConversationRun, children.run_id, with_for_update=True)
        assert parent is not None
        owner = claim_run_owner(parent, "worker")
        await holder.commit()
        output = tmp_path / "output"
        output.mkdir()
        with run_fence_scope(owner):
            recorder = ArtifactDeltaRecorder(
                session_factory=children.sessions,
                context=ArtifactRuntimeContext(
                    conversation_id=children.conversation_id,
                    org_context=children.context,
                    agent_id=children.agent_id,
                    assistant_msg_id=str(children.run_id),
                    output_dir=output,
                ),
                storage=LocalArtifactStorageBackend(tmp_path / "stored"),
            )
            await recorder.prepare()
        (output / "report.md").write_text("report")
        recorder.session_factory = lambda: writer
        await holder.get(Conversation, children.conversation_id, with_for_update=True)
        pid = await writer.scalar(text("select pg_backend_pid()"))
        assert pid
        pending = asyncio.create_task(
            recorder.collect_after_tool_result(tool_name="write_file", tool_call_id="call")
        )
        try:
            await _wait_for_database_lock(holder, pid)
            await holder.refresh(parent, with_for_update={"nowait": True})
        finally:
            await holder.rollback()
            await pending
        saved = await holder.scalars(
            select(ConversationArtifact.logical_path).filter_by(
                conversation_id=children.conversation_id
            )
        )
        assert [path.rpartition("/")[2] for path in saved] == ["report.md"]
