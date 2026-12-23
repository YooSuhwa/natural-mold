import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.seed.e2e_scope import E2E_ORG_ID, E2E_TENANT_ID
from app.team.e2e_reply import before_reply


async def test_reply_barrier_is_consumed_once_by_the_bound_live_worker(tmp_path, monkeypatch):
    ctx = OrgContext(E2E_ORG_ID, E2E_TENANT_ID, uuid4())
    fence = RunFence(uuid4(), "worker", 1, uuid4(), ctx, uuid4())
    for k, v in {
        "MOLDY_TEST_RUN_ROOT": str(tmp_path),
        "E2E_LANE": "live",
        "E2E_PROJECT": "live-manual",
    }.items():
        monkeypatch.setenv(k, v)
    for k, v in {
        "e2e_test_helpers_enabled": True,
        "e2e_seed_user_enabled": True,
        "e2e_scripted_model_enabled": False,
        "database_url": "postgresql://localhost/moldy_e2e_live_abcd_c",
    }.items():
        monkeypatch.setattr(settings, k, v)
    directory = tmp_path / f"reply-{fence.conversation_id}"
    directory.mkdir()
    q, nonce = uuid4(), uuid4()
    key = f"{nonce}-{fence.run_id}-{q}"
    (directory / "armed").write_text(str(nonce))
    (directory / f"{key}.pause").touch()
    await before_reply(replace(fence, conversation_id=uuid4()), q)
    await before_reply(replace(fence, tenant=replace(ctx, org_id=uuid4())), q)
    with monkeypatch.context() as patch:
        patch.setattr(settings, "app_env", "production")
        await before_reply(fence, q)
    assert (directory / "armed").exists()
    for other, question in ((replace(fence, run_id=uuid4()), q), (fence, uuid4())):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(before_reply(other, question), 0.01)
        assert (directory / "armed").exists()
        assert not (directory / f"{key}.ack").exists()
    stale = directory / f"{key}.release"
    stale.touch()
    with pytest.raises(ToolRecoveryBlocked):
        await before_reply(fence, q)
    assert (directory / "armed").exists()
    stale.unlink()
    task = asyncio.create_task(before_reply(fence, q))
    await asyncio.sleep(0)
    assert (directory / f"{key}.ack").exists()
    assert not task.done()
    with pytest.raises(ToolRecoveryBlocked):
        await before_reply(fence, q)
    (directory / f"{key}.release").touch()
    await task
    assert (directory / f"{key}.done").is_file()
    assert not (directory / "armed").exists()
    (directory / "armed").write_text(str(nonce))
    with pytest.raises(ToolRecoveryBlocked):
        await before_reply(fence, q)
    next_nonce = uuid4()
    (directory / "armed").write_text(str(next_nonce))
    following = f"{next_nonce}-{fence.run_id}-{q}"
    (directory / f"{following}.pause").touch()
    real_timeout = asyncio.timeout
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "timeout", lambda _: real_timeout(0.01))
        with pytest.raises(ToolRecoveryBlocked):
            await before_reply(fence, q)
    assert (directory / f"{following}.ack").is_file()
    assert not (directory / f"{following}.done").exists()


async def cancel_when_acknowledged(db, fence, tmp_path, monkeypatch, gate):
    from sqlalchemy import select

    from app.models.conversation_child_task import ConversationChildTask
    from app.models.team import Message
    from app.seed import e2e_scope
    from app.services.child_tasks_api import cancel_child
    from app.team import e2e_reply

    monkeypatch.setattr(e2e_reply, "live_root", lambda: tmp_path)
    monkeypatch.setattr(e2e_scope, "E2E_ORG_ID", fence.tenant.org_id)
    monkeypatch.setattr(e2e_scope, "E2E_TENANT_ID", fence.tenant.tenant_id)
    directory = tmp_path / f"reply-{fence.conversation_id}"
    directory.mkdir()
    nonce = uuid4()
    (directory / "armed").write_text(str(nonce))
    await gate.wait()
    while True:
        qid = await db.scalar(
            select(Message.id).filter_by(kind="question", source_run_id=fence.run_id)
        )
        await db.commit()
        if qid:
            break
        await asyncio.sleep(0.02)
    key = f"{nonce}-{fence.run_id}-{qid}"
    (directory / f"{key}.pause").touch()

    async def observe(extension):
        for _ in range(5000):
            if (directory / f"{key}.{extension}").exists():
                return
            await asyncio.sleep(0.02)
        pytest.fail(f"Missing {extension} from worker")

    await observe("ack")
    child = (
        await db.scalars(
            select(ConversationChildTask).filter_by(
                tool_call_id="first", current_run_id=fence.run_id
            )
        )
    ).one()
    status = await cancel_child(db, fence.conversation_id, child.id, fence.tenant)
    assert status.status == "cancelled"
    (directory / f"{key}.release").touch()
    await observe("done")
