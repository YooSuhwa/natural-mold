import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.org_context import OrgContext
from app.chat_recovery import fence
from app.config import settings
from app.database import tenant_session
from app.models.execution_contract import Participant
from app.models.team import Message, Task, Team, TeamSetting
from app.services import conversation_run_queue_service as queue
from app.services.conversation_run_state import transition_run
from app.services.execution_contract.identity import ContractError
from app.team.messages import send
from tests.integration.test_execution_contract import (
    engines as engines,
)
from tests.integration.test_execution_contract import (
    isolated_urls as isolated_urls,
)
from tests.integration.test_execution_contract import (
    seed_chat,
)
from tests.test_team_messages import members

pytestmark = pytest.mark.integration


async def test_concurrent_questions_and_rls(engines, monkeypatch):
    admin, app = engines
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with AsyncSession(admin) as db:
        cid, _ = await seed_chat(db, ctx)
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        await queue.enqueue_input(
            db,
            conversation_id=cid,
            context=ctx,
            client_request_id="first",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "team"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        await db.commit()
        start = await queue.claim_next_input(db, conversation_id=cid, context=ctx)
        assert start
        run = start.run
        await transition_run(db, run, "running", worker_instance_id="worker")
        token = fence.claim_run_owner(run, "worker")
        await db.commit()
        actor = (await db.scalars(select(Participant))).one()
        root, *children = await members(db, run, actor, token, 7)
    limit = asyncio.Semaphore(2)

    async def submit(i):
        async with limit, tenant_session(ctx, maker=sessions) as db:
            row = await send(
                db,
                children[i % 7],
                str(i),
                "question" if i == 0 else "share",
                f"본문 {i}",
                to=root.task_id,
            )
            await db.commit()
            return row.id

    ids = await asyncio.wait_for(asyncio.gather(*(submit(i) for i in [0, 0, *range(1, 40)])), 60)
    assert len(set(ids)) == 40 and ids[0] == ids[1]

    await _consume_batch(sessions, root, ids, monkeypatch)

    async def reply(key):
        async with tenant_session(ctx, maker=sessions) as db:
            try:
                await send(db, root, key, "reply", key, question_id=ids[0])
                await db.commit()
                return True
            except ContractError as exc:
                assert str(exc) == "team_unavailable"
                return False

    assert sum(await asyncio.gather(reply("one"), reply("two"))) == 1
    async with tenant_session(ctx, maker=sessions) as db:
        assert (
            await db.scalars(select(Message.sequence).order_by(Message.sequence))
        ).all() == list(range(1, 42))
        assert await db.scalar(select(func.count()).select_from(Task)) == 8
        assert await db.scalar(select(Team.held_replies)) == 0
    for other in [
        OrgContext(ctx.org_id, uuid4(), ctx.user_id),
        OrgContext(uuid4(), ctx.tenant_id, ctx.user_id),
    ]:
        async with tenant_session(other, maker=sessions) as db:
            for table in [Team, Task, TeamSetting, Message]:
                assert await db.scalar(select(func.count()).select_from(table)) == 0


async def _consume_batch(sessions, root, messages, monkeypatch):
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.team.live import TeamModelMiddleware
    from app.tenancy.checkpoint_audit import run_configurable

    seen = []

    class Model(FakeMessagesListChatModel):
        def _generate(self, messages, *args, **kwargs):
            seen.append([str(m.content) for m in messages if isinstance(m, HumanMessage)])
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr(fence, "async_session", sessions)
    token = root.fence
    agent = create_agent(
        Model(responses=[AIMessage("수신", id="first"), AIMessage("검토", id="second")]),
        middleware=[TeamModelMiddleware()],
        checkpointer=InMemorySaver(),
    )
    config = run_configurable(str(token.conversation_id), token.run_id, token.tenant.tenant_id)
    with fence.run_fence_scope(token):
        for text in ("수집", "확인"):
            await agent.ainvoke(
                {"messages": [HumanMessage(text)]},
                {"configurable": config},
                durability="sync",
            )
    async with tenant_session(token.tenant, maker=sessions) as db:
        rows = list(await db.scalars(select(Message).order_by(Message.sequence)))
        assert {m.id for m in rows} == set(messages)
        assert len(seen) == 2 and len(seen[0]) == 41
        assert all(str(m.id) in text for m, text in zip(rows, seen[0][1:], strict=True))
        assert seen[1] == ["수집", "확인"]
        assert all(m.state == "consumed" and m.read_at and m.consuming_checkpoint for m in rows)
        assert all(m.model_output_id == "first" and m.model_event_id for m in rows)
        assert len({m.model_event_id for m in rows}) == 1
