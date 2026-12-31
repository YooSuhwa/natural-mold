import json
from decimal import Decimal

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime import delegated_child_control as control
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware
from app.chat_recovery.fence import run_fence_scope
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.team import Delivery, Message
from app.team.live import TeamModelMiddleware
from app.team.messages import send
from app.team.tools import tools
from app.tenancy.checkpoint_audit import run_configurable
from tests.test_chat_recovery_tool_receipts import request
from tests.test_team_messages import setup

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


@pytest.fixture
async def priced(db, monkeypatch):
    from app.config import settings
    from app.models.agent import Agent
    from app.models.model import Model

    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100"))
    root, a, b = await setup(db)
    ctx = root.fence.tenant
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    model = (await db.scalars(select(Model).join(Agent, Agent.model_id == Model.id))).first()
    model.context_window = 1000
    model.max_output_tokens = 100
    model.cost_per_input_token = model.cost_per_output_token = Decimal("0.01")
    await db.commit()
    return root, a, b


async def test_unpriced_active_batch_never_leaves_database(db, priced, monkeypatch):
    from app.config import settings
    from app.services.execution_contract.identity import ContractError
    from app.team.live import claim_next

    root, sender, _ = priced
    report = await send(db, sender, "one", "report", "실적", to=root.task_id)
    await db.commit()
    monkeypatch.setattr(settings, "team_messaging_budget", None)
    with run_fence_scope(root.fence), pytest.raises(ContractError, match="budget_required"):
        await claim_next(root.fence)
    await db.refresh(report)
    assert report.state == "next" and not report.read_at
    assert not await db.scalar(select(Delivery.id))


async def test_batch_changed_during_checkpoint_read_cannot_be_confirmed(db, priced, monkeypatch):
    from app.agent_runtime import delegated_child_checkpoint as saving

    root, a, b = priced
    one = await send(db, a, "first", "report", "first", to=root.task_id)
    two = await send(db, b, "second", "report", "second", to=root.task_id)
    await db.commit()
    read = saving.checkpoint_messages

    async def change(saver, saved):
        messages = await read(saver, saved)
        await db.refresh(two)
        assert two.state == "inflight"
        two.version += 1
        await db.commit()
        return messages

    monkeypatch.setattr(saving, "checkpoint_messages", change)

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    graph = create_agent(
        Model(responses=[AIMessage("done", id="output")]),
        middleware=[TeamModelMiddleware()],
        checkpointer=InMemorySaver(),
    )
    fence = root.fence
    with run_fence_scope(fence):
        await graph.ainvoke(
            {"messages": [HumanMessage("task")]},
            {
                "configurable": run_configurable(
                    str(fence.conversation_id), fence.run_id, fence.tenant.tenant_id
                )
            },
            durability="sync",
        )
    for row in (one, two):
        await db.refresh(row)
        assert row.model_output_id == "output"
        assert row.state == "inflight" and not row.read_at and not row.consuming_checkpoint
    delivery = (await db.scalars(select(Delivery))).one()
    assert delivery.active and delivery.state == "dispatched"


async def test_active_graph_receives_and_answers_once(db, priced):
    root, a, b = priced
    q = await send(db, a, "question", "question", "대상 지역?", to=root.task_id)
    r = await send(db, b, "additional", "report", "추가 자료", to=root.task_id)
    await db.commit()
    fence = root.fence
    inputs = []
    offered = []

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            offered.append({t.name for t in tools})
            return self

        def _generate(self, messages, *args, **kwargs):
            inputs.append([m.content for m in messages if isinstance(m, HumanMessage)])
            return super()._generate(messages, *args, **kwargs)

    model = Model(
        responses=[
            AIMessage(
                content="",
                id="first",
                tool_calls=[
                    {
                        "id": "reply1",
                        "name": "reply_team_message",
                        "args": {"question_id": str(q.id), "text": "국내"},
                    }
                ],
            ),
            AIMessage(content="완료", id="second"),
        ]
    )
    graph = create_agent(
        model,
        tools=tools(child=False),
        middleware=[TeamModelMiddleware(), RecoveryToolMiddleware()],
        checkpointer=InMemorySaver(),
    )
    with run_fence_scope(fence):
        output = await graph.ainvoke(
            {"messages": [HumanMessage(content="시장 조사")]},
            {
                "configurable": run_configurable(
                    str(fence.conversation_id), fence.run_id, fence.tenant.tenant_id
                )
            },
            durability="sync",
        )
    assert len(inputs) == 2 and inputs[1] == inputs[0] and len(inputs[0]) == 3
    assert str(q.id) in inputs[0][-2] and "추가 자료" in inputs[0][-1]
    assert offered and all(
        names == {"reply_team_message", "request_user_decision"} for names in offered
    )
    await db.refresh(r)
    assert r.state == "consumed" and r.model_event_id
    assert all("대상 지역?" not in str(m.content) for m in output["messages"])
    await db.refresh(q)
    assert q.state == "consumed" and q.consuming_checkpoint and q.model_event_id
    assert r.model_event_id == q.model_event_id
    delivery = (await db.scalars(select(Delivery))).one()
    assert delivery.message_id == q.id and delivery.state == "consumed" and not delivery.active
    from app.models.execution_contract import Reservation

    assert (await db.scalars(select(Reservation.max_amount))).one() == Decimal("11")
    reply = (await db.scalars(select(Message).filter_by(question_id=q.id))).one()
    assert reply.body == "국내" and reply.recipient_id == a.task_id
    receipt = await db.get_one(ConversationRunToolReceipt, (fence.run_id, "reply1"))
    assert receipt.status == "completed" and str(reply.id) in receipt.result_json["content"]


async def test_same_call_from_two_physical_children_keeps_distinct_references(db):
    root, a, b = await setup(db)
    fence = root.fence
    tool = next(t for t in tools(child=True) if t.name == "send_team_message")
    children = (
        await db.scalars(select(ConversationChildTask).order_by(ConversationChildTask.tool_call_id))
    ).all()
    await db.commit()
    for task in children:
        lifecycle = control.ChildTaskLifecycle(
            fence.tenant,
            fence.conversation_id,
            task.child_agent_id,
            task.role,
            recovery_pin="a" * 64,
        )
        token = control._invocation.set(
            control._Invocation(
                lifecycle, task.id, fence.run_id, task.tool_call_id, task.checkpoint_ns
            )
        )
        try:
            with run_fence_scope(fence):
                req = request(tool, to=str(root.task_id), kind="share", text="참고 자료")

                async def invoke(req):
                    return await tool.ainvoke(req.tool_call)

                response = await RecoveryToolMiddleware().awrap_tool_call(req, invoke)
                assert isinstance(response, ToolMessage) and isinstance(response.content, str)
                assert json.loads(response.content)["status"] == "next"
                from app.chat_recovery.receipts import ToolRecoveryBlocked

                async def forbidden(req):
                    pytest.fail("A confirmed message was dispatched twice")

                restored = await RecoveryToolMiddleware().awrap_tool_call(req, forbidden)
                assert isinstance(restored, ToolMessage) and restored.content == response.content
                wrong = request(tool, to=str(root.task_id), kind="share", text="변경")
                with pytest.raises(ToolRecoveryBlocked):
                    await RecoveryToolMiddleware().awrap_tool_call(wrong, forbidden)

        finally:
            control._invocation.reset(token)
    rows = (await db.scalars(select(Message))).all()
    assert {r.sender_id for r in rows} == {a.task_id, b.task_id}
    receipts = (await db.scalars(select(ConversationRunToolReceipt))).all()
    assert {json.loads(r.result_json["content"])["message_id"] for r in receipts} == {
        str(r.id) for r in rows
    }

    from app.chat_recovery.receipts import blocking_receipt_code

    assert await blocking_receipt_code(db, fence.run_id) == "recovery_effect_unconfirmed"
    assert await blocking_receipt_code(db, fence.run_id, team_fence=fence) is None
    original = receipts[0].result_json
    receipts[0].result_json = {**receipts[0].result_json, "content": "{}"}
    await db.commit()
    assert (
        await blocking_receipt_code(db, fence.run_id, team_fence=fence)
        == "recovery_effect_unconfirmed"
    )

    receipts[0].result_json = original
    from app.models.organization import Organization

    org = await db.get_one(Organization, fence.tenant.org_id)
    org.settings = {
        **(org.settings or {}),
        "features": {"agents.team_parent": False, "agents.team_peer": True},
    }
    await db.commit()
    assert (
        await blocking_receipt_code(db, fence.run_id, team_fence=fence)
        == "recovery_effect_unconfirmed"
    )


async def answer_in_active_graph(fence, question_id):
    """The first answer is blank, so the question has to be in the second request as well."""

    class Parent(FakeMessagesListChatModel):
        def bind_tools(self, *args, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            if not any(isinstance(m, ToolMessage) for m in messages):
                assert str(question_id) in messages[-1].content
                assert "조사 기준은?" in messages[-1].content
            return super()._generate(messages, *args, **kwargs)

    model = Parent(
        responses=[
            AIMessage(content="", id="blank"),
            AIMessage(
                content="",
                id="review-question",
                tool_calls=[
                    {
                        "id": "parent-response",
                        "name": "reply_team_message",
                        "args": {"question_id": str(question_id), "text": "가입 후만 포함"},
                    }
                ],
            ),
            AIMessage(content="완료", id="answer-finished"),
        ]
    )
    graph = create_agent(
        model,
        tools=tools(child=False),
        middleware=[EmptyContentRetryMiddleware(), TeamModelMiddleware(), RecoveryToolMiddleware()],
        checkpointer=InMemorySaver(),
    )
    with run_fence_scope(fence):
        await graph.ainvoke(
            {"messages": [HumanMessage(content="설문을 정리해 주세요")]},
            {
                "configurable": run_configurable(
                    str(fence.conversation_id), fence.run_id, fence.tenant.tenant_id
                )
            },
            durability="sync",
        )


async def test_ambiguous_provider_output_id_never_attaches_the_last_calls_cost(db, priced):
    from langchain.agents.middleware import AgentMiddleware

    class Duplicate(AgentMiddleware):
        async def awrap_model_call(self, request, handler):
            await handler(request)
            return await handler(request)

    root, sender, _ = priced
    report = await send(db, sender, "one", "report", "실적", to=root.task_id)
    await db.commit()
    fence = root.fence
    model = FakeMessagesListChatModel(
        responses=[AIMessage("첫 호출", id="reuse"), AIMessage("두 번째 호출", id="reuse")]
    )
    graph = create_agent(
        model, middleware=[TeamModelMiddleware(), Duplicate()], checkpointer=InMemorySaver()
    )
    with run_fence_scope(fence):
        await graph.ainvoke(
            {"messages": [HumanMessage(content="정리")]},
            {
                "configurable": run_configurable(
                    str(fence.conversation_id), fence.run_id, fence.tenant.tenant_id
                )
            },
            durability="sync",
        )
    await db.refresh(report)
    assert report.state == "review"
    held = (await db.scalars(select(Delivery))).one()
    assert held.state == "review" and not held.active
    assert not report.model_event_id and not report.read_at and not report.consuming_checkpoint


async def test_user_decision_replay_uses_one_signed_request_and_rechecks_owner(db):
    from app.chat_recovery.receipts import ToolRecoveryBlocked, blocking_receipt_code

    root, child, _ = await setup(db)
    q = await send(db, child, "topic", "question", "대상 지역?", to=root.task_id)
    await db.commit()
    tool = next(t for t in tools(child=False) if t.name == "request_user_decision")
    req = request(tool, question_id=str(q.id), reason="지역을 지정해 주세요.")
    middleware = RecoveryToolMiddleware()

    async def invoke(req):
        return await tool.ainvoke(req.tool_call)

    async def forbidden(req):
        pytest.fail("the decision was requested twice")

    with run_fence_scope(root.fence):
        first = await middleware.awrap_tool_call(req, invoke)
        await db.refresh(q)
        assert q.decision == "user" and q.reason and q.version > 1
        version = q.version
        await db.commit()
        second = await middleware.awrap_tool_call(req, forbidden)
        assert first == second
        assert not await blocking_receipt_code(db, root.fence.run_id, team_fence=root.fence)
        await db.refresh(q)
        assert q.version == version
        q.decision = "expired"
        await db.commit()
        with pytest.raises(ToolRecoveryBlocked):
            await middleware.awrap_tool_call(req, forbidden)


@pytest.mark.parametrize("changed", [False, True])
async def test_active_batch_recovers_original_inputs_only(db, priced, monkeypatch, changed):
    from app.models.execution_contract import Reservation
    from app.models.model import Model
    from app.services.execution_contract.identity import ContractError
    from app.team import delivery
    from app.team.live import claim_next

    root, a, b = priced
    first = await send(db, a, "one", "report", "첫 번째", to=root.task_id)
    second = await send(db, b, "two", "report", "두 번째", to=root.task_id)
    await db.commit()

    async def stopped(*args, **kwargs):
        raise RuntimeError("after reservation")

    with monkeypatch.context() as patch, run_fence_scope(root.fence):
        patch.setattr(delivery, "claim_effect", stopped)
        with pytest.raises(RuntimeError, match="after reservation"):
            await claim_next(root.fence)
    receipt = (await db.scalars(select(Delivery))).one()
    assert receipt.active and receipt.state == "reserved"
    later = await send(db, a, "three", "report", "다음 요청", to=root.task_id)
    if changed:
        model = (await db.scalars(select(Model))).one()
        model.cost_per_input_token = Decimal("0.02")
    await db.commit()
    with run_fence_scope(root.fence):
        if changed:
            with pytest.raises(ContractError, match="team_unavailable"):
                await claim_next(root.fence)
        else:
            assert list(await claim_next(root.fence)) == [first.id, second.id]
    await db.refresh(later)
    await db.refresh(receipt)
    assert receipt.state == ("reserved" if changed else "dispatched")
    assert later.state == "next" and not later.consuming_run_id
    assert (await db.scalars(select(Reservation.reservation_id))).one() == receipt.reservation_id
