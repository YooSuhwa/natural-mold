"""Drive the installed prepared graph and inspect its durable Room effect records."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import recovery_tool_middleware
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.prepared_run_registry import LEASE_MISSING
from app.agent_runtime.room_credentials import room_actor_policy
from app.agent_runtime.tool_access_policy import ToolOrigin
from app.agent_runtime.tool_factory import create_builtin_tool
from app.chat_recovery.fence import RunFence, RunOwnershipLost, fence_for_run, run_fence_scope
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked, blocking_receipt_code
from app.models.conversation_run import ConversationRunToolReceipt, utc_now_naive
from app.services.agent_execution_runtime import (
    RuntimeOwnershipRequest,
    materialize_prepared_execution,
)
from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
from tests.authz import prepared_materialization_testkit as kit
from tests.conftest import TestSession
from tests.rooms.room_prepared_fixture import seed_prepared_room


@pytest.mark.parametrize("lose_ack", [False, True], ids=["complete", "child-effect-unknown"])
async def test_prepared_room_journals_root_delegation_and_child_effects(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lose_ack: bool
) -> None:
    registry = kit.fresh_registry(monkeypatch)
    rows, model, room, cfg = await seed_prepared_room(db)
    rows.run.status = "queued"
    await db.commit()
    date = create_builtin_tool("builtin:current_datetime")
    assert date is not None
    day_call = AIMessage("", tool_calls=[{"name": date.name, "args": {}, "id": "child-read"}])
    provider = kit.ScriptedFactory(
        {
            model.model_name: [
                kit.echo_call("root-effect"),
                kit.task_call("general-purpose", "delegate"),
                day_call,
                kit.echo_call("child-effect"),
                AIMessage("child done"),
                AIMessage("root done"),
            ]
        }
    )
    prepared = kit.inputs(
        tmp_path,
        thread_id=str(room.conversation_id),
        room_context=room,
        room_actor_policies={"root": room_actor_policy(cfg)},
        private_summary_history=True,
        model=LeaseModelSpec(model.provider, model.model_name, ""),
        tools=(kit.echo, date),
        tool_origins=(
            kit.ECHO_ORIGIN,
            ToolOrigin(date.name, "builtin", "builtin:current_datetime"),
        ),
    )
    lease = await materialize_prepared_execution(
        RuntimeOwnershipRequest(rows.run.id, room.conversation_id, room.agent_id, room),
        prepare_inputs=kit.resolver(prepared),
        schedule=AsyncMock(),
        seams=kit.seams(provider),
    )
    await db.refresh(rows.run)
    fence = fence_for_run(rows.run)
    assert fence.generation == 1 and rows.run.runtime_materialization_sha256 == lease.digest

    async def invoke() -> dict[str, Any]:
        return await lease.runnable.ainvoke(
            {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
        )

    try:
        for stale in (None, replace(fence, run_id=uuid4()), replace(fence, owner_token=uuid4())):
            with run_fence_scope(stale), pytest.raises(RunOwnershipLost):
                await invoke()
        assert not kit.SENDS and not kit.ECHOED
        if lose_ack:
            confirm = recovery_tool_middleware.confirm_dispatch

            async def lose_child_reply(
                owner: RunFence, call: ToolDispatch, result: dict[str, Any] | None, **kwargs: Any
            ) -> None:
                if call.call_id == "child-effect":
                    raise ConnectionError("effect happened but its acknowledgment was lost")
                await confirm(owner, call, result, **kwargs)

            monkeypatch.setattr(recovery_tool_middleware, "confirm_dispatch", lose_child_reply)
        with run_fence_scope(fence):
            if lose_ack:
                with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
                    await invoke()
            else:
                assert (await invoke())["messages"][-1].content == "root done"
        assert kit.ECHOED == ["root-effect", "child-effect"]
        async with TestSession() as observed:
            receipts = list(
                await observed.scalars(
                    select(ConversationRunToolReceipt).where(
                        ConversationRunToolReceipt.run_id == rows.run.id
                    )
                )
            )
            assert {(r.tool_call_id, r.effect_kind, r.status) for r in receipts} == {
                ("root-effect", "external_write", "completed"),
                ("delegate", "external_write", "started" if lose_ack else "completed"),
                ("child-read", "read", "completed"),
                ("child-effect", "external_write", "started" if lose_ack else "completed"),
            }
            assert all(r.owner_generation == 1 for r in receipts)
            assert all(r.result_json is None for r in receipts if r.effect_kind != "read")
            saved_read = next(r for r in receipts if r.effect_kind == "read").result_json
            assert saved_read is not None and saved_read["name"] == date.name
            assert (
                await blocking_receipt_code(observed, rows.run.id) == "recovery_effect_unconfirmed"
            )
    finally:
        await registry.terminalize(rows.run.id)

    if lose_ack:
        assert await terminalize_orphaned_prepared_runs(
            session_factory=TestSession, stale_before=utc_now_naive(), run_id=rows.run.id
        ) == [rows.run.id]
        await db.refresh(rows.run)
        await db.refresh(rows.assignment)
        assert (rows.run.status, rows.run.error_code) == ("failed", LEASE_MISSING)
        assert (rows.assignment.status, rows.assignment.wait_reason) == (
            "waiting",
            "result_unknown",
        )
        assert kit.ECHOED == ["root-effect", "child-effect"]
