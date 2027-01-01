"""An answer that is made again in a chat whose agent read a teammate's message."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime import checkpointer
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.authz.org_context import OrgContext
from app.authz.worker_conversation_scope import WorkerConversationTarget
from app.chat_recovery import fence
from app.conversation_reference.lineage import KEY as REFERENCES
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
from app.services.returned_turns import shown_turns
from app.team.context import can_read_thread, require_current_context
from app.team.live import TeamModelMiddleware
from app.team.messages import send
from app.team.settings import TeamPolicy, read_policy, save_policy
from app.team.withdrawn import ask_without, leave_out, tainted_work
from app.tenancy.checkpoint_audit import run_configurable
from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.integration.test_team_messages import _batch_team

pytestmark = pytest.mark.integration

REPORT = "지역별 매출"


class _Model(FakeMessagesListChatModel):
    seen: list[list[str]] = []

    def _generate(self, messages, *args, **kwargs):
        self.seen.append([str(m.content) for m in messages if isinstance(m, HumanMessage)])
        return super()._generate(messages, *args, **kwargs)


class _LeavesOut(AgentMiddleware):
    async def awrap_model_call(self, request, handler):
        return await ask_without(request, handler)


@dataclass
class _Chat:
    """A chat whose agent has one message of a teammate to read."""

    id: UUID
    ctx: OrgContext
    sessions: Any
    saver: InMemorySaver
    model: _Model
    agent: Any

    async def ask(self, token, said, **at):
        scope = run_configurable(str(self.id), token.run_id, self.ctx.tenant_id)
        with fence.run_fence_scope(token):
            await self.agent.ainvoke(
                {"messages": said}, {"configurable": {**scope, **at}}, durability="sync"
            )

    async def start(self, operation):
        async with tenant_session(self.ctx, maker=self.sessions) as db:
            before = await db.get_one(Conversation, self.id)
            assert before.agent_id
            accepted = await admit_chat_execution(
                db,
                OwnedExecutionRequest(
                    conversation_id=self.id,
                    root_agent_id=before.agent_id,
                    context=self.ctx,
                    source="chat",
                    run_source=operation,
                    input_preview=None,
                ),
            )
            run = await db.get_one(ConversationRun, accepted.run_id)
            await transition_run(db, run, "running", worker_instance_id="worker")
            token = fence.claim_run_owner(run, "worker")
            await db.commit()
        with fence.run_fence_scope(token):
            return await leave_out(token, run, again=False)

    async def finish(self, token, **target):
        with fence.run_fence_scope(token):
            run, status = await _transition(
                token.run_id,
                "completed",
                worker_instance_id="worker",
                run_metrics=RunMetricsAccumulator(started_at=None),
                model_name="test",
                tenant=self.ctx,
                **target,
            )
        return run and run.status, status


async def _told_once(engines, monkeypatch, *words):
    sessions, root, children = await _batch_team(engines, monkeypatch)
    ctx, saver = root.fence.tenant, InMemorySaver()
    for place in ("app.database", "app.chat_recovery.fence"):
        monkeypatch.setattr(f"{place}.async_session", sessions)
    monkeypatch.setattr(worker, "async_session", sessions)
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: saver)
    async with tenant_session(ctx, maker=sessions) as db:
        await send(db, children[0], "one", "report", REPORT, to=root.task_id)
        await db.commit()
    model = _Model(responses=[AIMessage(word, id=word) for word in words], seen=[])
    agent = create_agent(
        model, middleware=[_LeavesOut(), TeamModelMiddleware()], checkpointer=saver
    )
    return _Chat(root.fence.conversation_id, ctx, sessions, saver, model, agent), root.fence


async def test_a_new_answer_is_chosen_and_the_chat_goes_on_with_what_the_team_said(
    engines, monkeypatch
):
    chat, first = await _told_once(engines, monkeypatch, "정리", "요약", "새 요약", "끝")
    ctx = chat.ctx
    await chat.ask(first, [HumanMessage("시장 조사", id="q1")])
    await chat.ask(first, [HumanMessage("요약해 줘", id="q2")])
    assert await chat.finish(first) == ("completed", "completed")
    point = next(
        row.checkpoint["id"]
        for row in chat.saver.list(
            {"configurable": {"thread_id": str(chat.id), "checkpoint_ns": ""}}
        )
        if [m.id for m in row.checkpoint["channel_values"].get("messages", ())][-1:] == ["q2"]
    )

    again = await chat.start("regenerate")
    async with tenant_session(ctx, maker=chat.sessions) as db:
        run = await db.get_one(ConversationRun, again.run_id)
        run.metadata_json = {**(run.metadata_json or {}), FORK_SELECTION_KEY: None}
        db.add(
            AgUiCommandReceipt(
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                conversation_id=chat.id,
                public_run_id=str(uuid4()),
                request_digest="a" * 64,
                checkpoint_id=point,
                run_id=again.run_id,
            )
        )
        await db.commit()
    await chat.ask(again, [], checkpoint_id=point)
    target = WorkerConversationTarget(chat.id, ctx)
    assert await chat.finish(again, fork_target=target) == ("completed", "completed")

    async with tenant_session(ctx, maker=chat.sessions) as db:
        head = (await db.get_one(Conversation, chat.id)).active_branch_checkpoint_id
        assert head
        await conversation_checkpointer(str(chat.id), ctx, db=db)
        row = (await db.scalars(select(Message))).one()
        assert row.state == "consumed"
    await chat.ask(await chat.start("chat"), [HumanMessage("다음", id="q3")], checkpoint_id=head)
    assert [REPORT in " ".join(said) for said in chat.model.seen] == [True] * 4
    assert chat.model.seen[-1] == [*chat.model.seen[-2], "다음"]


async def test_the_chat_goes_on_without_it_after_the_team_was_turned_off_and_on_again(
    engines, monkeypatch
):
    chat, first = await _told_once(engines, monkeypatch, "정리", "하나 답", "둘 답")
    await chat.ask(first, [HumanMessage("시장 조사", id="q1")])
    assert await chat.finish(first) == ("completed", "completed")
    for on, question in ((False, "하나"), (True, "둘")):
        async with tenant_session(chat.ctx, maker=chat.sessions) as db:
            agent = (await db.get_one(Conversation, chat.id)).agent_id
            assert agent
            revision = (await read_policy(db, chat.ctx, agent)).revision
            policy = TeamPolicy(revision=revision, team_parent=on, team_peer=on)
            await save_policy(db, chat.ctx, agent, policy)
            await db.commit()
        token = await chat.start("chat")
        async with tenant_session(chat.ctx, maker=chat.sessions) as db:
            assert not await can_read_thread(db, chat.ctx, chat.id)
            await require_current_context(db, token)
            turns = await shown_turns(db, chat.ctx, chat.id)
            assert first.run_id in turns.denied and token.run_id not in turns.denied
            assert turns.unshown == token.withdrawn
            assert not await tainted_work(db, turns.unshown)
        await chat.ask(token, [HumanMessage(question, id=question)])
        assert await chat.finish(token) == ("completed", "completed")
    assert [REPORT in " ".join(said) for said in chat.model.seen] == [True, False, False]
    assert chat.model.seen[1:] == [["시장 조사", "하나"], ["시장 조사", "하나", "둘"]]

    async with tenant_session(chat.ctx, maker=chat.sessions) as db:
        run = await db.get_one(ConversationRun, token.run_id)
        run.metadata_json = {**(run.metadata_json or {}), REFERENCES: {f"chat/{uuid4()}": "seen"}}
        await db.commit()
    later = await chat.start("chat")
    assert later.withdrawn == token.withdrawn | {token.run_id}
    async with tenant_session(chat.ctx, maker=chat.sessions) as db:
        assert token.run_id in (await shown_turns(db, chat.ctx, chat.id)).denied
