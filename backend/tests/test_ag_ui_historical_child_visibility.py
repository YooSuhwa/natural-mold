"""An accepted continuation can restore its issuer only on the chosen native branch."""

from uuid import UUID, uuid4

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver

from app.models.conversation import Conversation
from app.services.ag_ui_historical_child_visibility import _original_checkpoint, _Successor
from tests.authz.unit_scope_fixture import unit_context


@pytest.mark.asyncio
async def test_original_requires_scoped_successor_on_the_same_root_lineage() -> None:
    saver = InMemorySaver()
    chat = Conversation(id=uuid4())
    ctx = unit_context(uuid4())
    issuer, successor, other = uuid4(), uuid4(), uuid4()
    root = {"thread_id": str(chat.id), "checkpoint_ns": ""}

    async def write(parent: str | None, run: UUID) -> str:
        config: RunnableConfig = {
            "configurable": {
                **root,
                "moldy_run_id": str(run),
                "moldy_tenant_id": str(ctx.tenant_id),
            }
        }
        if parent is not None:
            config["configurable"]["checkpoint_id"] = parent
        checkpoint = empty_checkpoint()
        await saver.aput(config, checkpoint, {}, {})
        return checkpoint["id"]

    older = await write(None, other)
    earlier = await write(older, issuer)
    original = await write(earlier, issuer)
    chosen = await write(original, successor)
    await write(original, other)
    orphaned = await write(earlier, issuer)
    receipt = _Successor(successor, "completed", original)
    assert await _original_checkpoint(saver, chat, ctx, issuer, receipt) is None
    chat.active_branch_checkpoint_id = chosen
    confirmed = await _original_checkpoint(saver, chat, ctx, issuer, receipt)
    assert confirmed is not None
    assert confirmed.saved.checkpoint["id"] == original and confirmed.latest_root_id == orphaned
    assert tuple(row.checkpoint["id"] for row in confirmed.earlier_issuer_checkpoints) == (earlier,)
    assert await _original_checkpoint(saver, chat, ctx, other, receipt) is None
    foreign_receipt = _Successor(other, "completed", original)
    assert await _original_checkpoint(saver, chat, ctx, issuer, foreign_receipt) is None


@pytest.mark.asyncio
async def test_repeated_ordinary_approvals_share_only_negative_child_evidence(monkeypatch) -> None:
    from types import SimpleNamespace

    from langgraph._internal._constants import TASKS
    from langgraph.types import Send

    chat = Conversation(id=uuid4())
    ctx = unit_context(uuid4())
    first, second, delegated, tail = [uuid4() for _ in range(4)]
    ids = [str(uuid4()) for _ in range(5)]
    scans = 0

    def config(i):
        return {
            "configurable": {
                "thread_id": str(chat.id),
                "checkpoint_ns": "",
                "checkpoint_id": ids[i],
            }
        }

    async def rows(_):
        nonlocal scans
        scans += 1
        for i, run in reversed(list(enumerate([first, second, delegated, delegated, tail]))):
            send = Send("tools", [{"name": "task" if i == 2 else "write_file"}])
            yield SimpleNamespace(
                config=config(i),
                parent_config=config(i - 1) if i else None,
                checkpoint={"id": ids[i], "channel_values": {TASKS: [send]}, "v": 4},
                metadata={
                    "moldy_run_id": str(run),
                    "moldy_tenant_id": str(ctx.tenant_id),
                    "step": i,
                },
            )

    saver = InMemorySaver()
    monkeypatch.setattr(saver, "alist", rows)
    cache = set()
    await _original_checkpoint(
        saver, chat, ctx, first, _Successor(second, "completed", ids[0]), cache
    )
    assert (
        await _original_checkpoint(
            saver, chat, ctx, second, _Successor(delegated, "completed", ids[1]), cache
        )
        is None
    )
    assert scans == 1
    delegated_receipt = _Successor(tail, "completed", ids[3])
    for _ in range(2):
        original = await _original_checkpoint(saver, chat, ctx, delegated, delegated_receipt, cache)
        assert original is not None and len(original.earlier_issuer_checkpoints) == 1
    assert scans == 3
