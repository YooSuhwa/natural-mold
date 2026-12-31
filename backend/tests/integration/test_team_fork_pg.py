"""An answer that is made again in a chat whose agent read a teammate's message."""

from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime import checkpointer
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.authz.worker_conversation_scope import WorkerConversationTarget
from app.chat_recovery import fence
from app.database import tenant_session
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.team import Message
from app.services import conversation_run_worker as worker
from app.services.ag_ui_fork_branch import FORK_SELECTION_KEY
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_transitions import _transition
from app.team.live import TeamModelMiddleware
from app.team.messages import send
from app.tenancy.checkpoint_audit import run_configurable
from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.integration.test_team_messages import _batch_team

pytestmark = pytest.mark.integration


class _Model(FakeMessagesListChatModel):
    seen: list[list[str]] = []

    def _generate(self, messages, *args, **kwargs):
        self.seen.append([str(m.content) for m in messages if isinstance(m, HumanMessage)])
        return super()._generate(messages, *args, **kwargs)


async def test_a_new_answer_is_chosen_and_the_chat_goes_on_with_what_the_team_said(
    engines, monkeypatch
):
    sessions, root, children = await _batch_team(engines, monkeypatch)
    ctx, chat = root.fence.tenant, root.fence.conversation_id
    saver = InMemorySaver()
    for place in ("app.database", "app.chat_recovery.fence"):
        monkeypatch.setattr(f"{place}.async_session", sessions)
    monkeypatch.setattr(worker, "async_session", sessions)
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: saver)
    async with tenant_session(ctx, maker=sessions) as db:
        await send(db, children[0], "one", "report", "지역별 매출", to=root.task_id)
        await db.commit()

    words = ("정리", "요약", "새 요약", "끝")
    model = _Model(responses=[AIMessage(word, id=word) for word in words])
    agent = create_agent(model, middleware=[TeamModelMiddleware()], checkpointer=saver)

    async def ask(token, said, **at):
        scope = run_configurable(str(chat), token.run_id, ctx.tenant_id)
        with fence.run_fence_scope(token):
            await agent.ainvoke(
                {"messages": said}, {"configurable": {**scope, **at}}, durability="sync"
            )

    async def start(operation):
        async with tenant_session(ctx, maker=sessions) as db:
            before = await db.get_one(Conversation, chat)
            assert before.agent_id
            accepted = await admit_chat_execution(
                db,
                OwnedExecutionRequest(
                    conversation_id=chat,
                    root_agent_id=before.agent_id,
                    context=ctx,
                    source="chat",
                    run_source=operation,
                    input_preview=None,
                ),
            )
            run = await db.get_one(ConversationRun, accepted.run_id)
            await transition_run(db, run, "running", worker_instance_id="worker")
            token = fence.claim_run_owner(run, "worker")
            await db.commit()
            return token

    async def finish(token, **target):
        with fence.run_fence_scope(token):
            run, status = await _transition(
                token.run_id,
                "completed",
                worker_instance_id="worker",
                run_metrics=RunMetricsAccumulator(started_at=None),
                model_name="test",
                tenant=ctx,
                **target,
            )
        return run and run.status, status

    await ask(root.fence, [HumanMessage("시장 조사", id="q1")])
    await ask(root.fence, [HumanMessage("요약해 줘", id="q2")])
    assert await finish(root.fence) == ("completed", "completed")
    point = next(
        row.checkpoint["id"]
        for row in saver.list({"configurable": {"thread_id": str(chat), "checkpoint_ns": ""}})
        if [m.id for m in row.checkpoint["channel_values"].get("messages", ())][-1:] == ["q2"]
    )

    again = await start("regenerate")
    async with tenant_session(ctx, maker=sessions) as db:
        run = await db.get_one(ConversationRun, again.run_id)
        run.metadata_json = {**(run.metadata_json or {}), FORK_SELECTION_KEY: None}
        db.add(
            AgUiCommandReceipt(
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                conversation_id=chat,
                public_run_id=str(uuid4()),
                request_digest="a" * 64,
                checkpoint_id=point,
                run_id=again.run_id,
            )
        )
        await db.commit()
    await ask(again, [], checkpoint_id=point)
    target = WorkerConversationTarget(chat, ctx)
    assert await finish(again, fork_target=target) == ("completed", "completed")

    async with tenant_session(ctx, maker=sessions) as db:
        head = (await db.get_one(Conversation, chat)).active_branch_checkpoint_id
        assert head
        await conversation_checkpointer(str(chat), ctx, db=db)
        row = (await db.scalars(select(Message))).one()
        assert row.state == "consumed"
    await ask(await start("chat"), [HumanMessage("다음", id="q3")], checkpoint_id=head)
    assert ["지역별 매출" in " ".join(said) for said in model.seen] == [True] * 4
    assert model.seen[-1] == [*model.seen[-2], "다음"]
