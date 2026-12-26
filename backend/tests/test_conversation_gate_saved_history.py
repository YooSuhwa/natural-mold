"""An old chat goes on after its company starts to block: saved text is hidden, new is refused."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Literal
from uuid import uuid4

import pytest
from deepagents.backends import StateBackend
from deepagents.middleware.subagents import create_sub_agent
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, Overwrite
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_compile import compile_children, compile_root
from app.agent_runtime.prepared_subagent_catalog import build_prepared_child_catalog
from app.agent_runtime.prepared_task_tool_handler import PreparedStateProjector
from app.agent_runtime.runtime_agent_builder import build_agent
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver, protect_checkpointer
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import checked_history_input_id, saved_history_scope
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.ingress import inspect_public_run_id, inspect_text
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import CompanyMinimum, GatePolicy, saved_content_policy
from app.conversation_gate.publication import RecipientPublication
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_history_input_ids import answers_saved_question
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.conftest import override_get_current_user
from tests.test_conversation_gate_model import _RecordingModel

pytestmark = pytest.mark.asyncio

EMAIL = "fixture.privacy@example.org"
RESIDENT = "900101-1234568"
CARD = "4111-1111-1111-1111"
PRIVATE = (EMAIL, RESIDENT, CARD)
POLICY = GatePolicy(
    uuid4(), "enforce", surface="web_chat", action="block", configured_mode="enforce"
)
MINIMUM = replace(
    POLICY,
    action="redact",
    minimums=(CompanyMinimum("ingress", ("common",), ("EMAIL", "CARD"), "block"),),
)
OLD_ID = "deadcafe-abcd-4bad-8fac-a01012345678"
OLD = HumanMessage(f"제 메일은 {EMAIL}, 번호는 {RESIDENT}입니다.", id=OLD_ID)


class Chat:
    """One thread whose first turn was saved without protection."""

    def __init__(self, policy: GatePolicy, *, prepared: bool, original: bool) -> None:
        self.policy = replace(policy, prohibit_original=not original)
        self.prepared = prepared
        self.store = InMemorySaver()
        self.thread = str(uuid4())
        self.sent: list[str] = []
        self.result = "보냈습니다."
        self.config: RunnableConfig = {"configurable": {"thread_id": self.thread}}
        self.model = _RecordingModel(responses=[AIMessage("확인했습니다.")])

    def graph(self, *responses: AIMessage, review: bool = False, protected: bool = True) -> Any:
        @tool
        def lookup(text: str) -> str:
            """Look up."""
            self.sent.append(text)
            return self.result

        self.model = _RecordingModel(responses=list(responses), seen=[])
        policy = self.policy if protected else None
        saver = protect_checkpointer(self.store, policy, thread_id=self.thread, run_id=None)
        rules = {"lookup": True} if review else None
        if self.prepared:
            common: dict[str, Any] = {
                "catalog": build_prepared_child_catalog(
                    None, model=self.model, tools=[lookup], permissions=None, stored_policy={}
                ),
                "projector": PreparedStateProjector(),
                "admission_factory": lambda: None,
                "backend": StateBackend(),
                "interrupt_on": rules,
                "skills": None,
            }
            with chat_model_build(policy):
                runnables, _ = compile_children(
                    **common, compile_child=create_sub_agent, parent_middleware=[], guards=None
                )
            graph = compile_root(
                **common,
                model=self.model,
                tools=[lookup],
                system_prompt="System",
                runnables=runnables,
                app_middleware=[],
                checkpointer=saver,
                memory=None,
                conversation_gate=policy,
            )
        else:
            with chat_model_build(policy):
                graph = build_agent(
                    self.model, [lookup], "System", checkpointer=saver, interrupt_on=rules
                )
        if isinstance(saver, ProtectedCheckpointSaver):
            saver.bind_graph(graph)
        return graph

    async def seed(self) -> None:
        call = {"name": "lookup", "id": "call_old", "args": {"text": f"{EMAIL} {CARD}"}}
        old = self.graph(
            AIMessage(f"{EMAIL}을 찾습니다.", tool_calls=[call]),
            AIMessage(f"{RESIDENT} 확인했습니다."),
            protected=False,
        )
        self.result = f"카드 {CARD}"
        await old.ainvoke({"messages": [OLD]}, self.config, durability="sync")
        self.result, self.sent = "보냈습니다.", []
        self.before = {row.checkpoint["id"] async for row in self.store.alist(self.config)}
        saved = repr((await old.aget_state(self.config)).values)
        assert all(value in saved for value in PRIVATE)

    async def ask(self, graph: Any, text: str = "이어서 정리해 주세요.") -> Any:
        question = HumanMessage(text, id=str(uuid4()))
        return await graph.ainvoke({"messages": [question]}, self.config, durability="sync")

    def assert_model_saw_no_original(self, calls: int) -> None:
        assert len(self.model.seen) == calls
        for sent in self.model.seen:
            assert not any(value in repr(sent) for value in PRIVATE)
            assert "[이메일]" in repr(sent) or "[카드번호]" in repr(sent)


@pytest.fixture(params=["ordinary", "prepared"])
def prepared(request: pytest.FixtureRequest) -> bool:
    return request.param == "prepared"


@pytest.fixture(params=["no-original", "original"])
def original(request: pytest.FixtureRequest) -> bool:
    return request.param == "original"


@pytest.fixture
async def chat(prepared: bool, original: bool) -> Chat:
    chat = Chat(POLICY, prepared=prepared, original=original)
    await chat.seed()
    return chat


async def test_an_old_chat_goes_on_with_its_private_text_hidden(chat: Chat) -> None:
    state = await chat.ask(chat.graph(AIMessage("정리했습니다.")))
    assert state["messages"][-1].content == "정리했습니다."
    chat.assert_model_saw_no_original(1)
    if chat.policy.prohibit_original:
        rows = [
            r async for r in chat.store.alist(chat.config) if r.checkpoint["id"] not in chat.before
        ]
        assert rows and not any(value in repr(rows) for value in PRIVATE)


async def test_a_company_minimum_that_blocks_does_not_end_an_old_chat(prepared: bool) -> None:
    chat = Chat(MINIMUM, prepared=prepared, original=False)
    await chat.seed()
    state = await chat.ask(chat.graph(AIMessage("정리했습니다.")))
    assert state["messages"][-1].content == "정리했습니다."
    chat.assert_model_saw_no_original(1)
    with pytest.raises(GateRejected):
        await inspect_text(chat.policy, f"새 메일 {EMAIL}")


async def test_new_private_input_is_still_refused_before_the_model(chat: Chat) -> None:
    with pytest.raises(GateRejected) as refused:
        await chat.ask(chat.graph(AIMessage("unused")), f"새 메일 {EMAIL}")
    assert refused.value.reason is GateReason.POLICY_BLOCKED and refused.value.status == 422
    assert chat.model.seen == []


@pytest.mark.parametrize("where", ["answer", "arguments", "result"])
async def test_new_private_output_is_still_refused(
    chat: Chat, where: Literal["answer", "arguments", "result"]
) -> None:
    text = EMAIL if where == "arguments" else "업무"
    call = {"name": "lookup", "id": "call_new", "args": {"text": text}}
    first = AIMessage(EMAIL) if where == "answer" else AIMessage("", tool_calls=[call])
    chat.result = f"담당자 {EMAIL}" if where == "result" else "없음"
    with pytest.raises(GateRejected) as refused:
        await chat.ask(chat.graph(first, AIMessage("unused")))
    assert refused.value.reason is GateReason.POLICY_BLOCKED
    chat.assert_model_saw_no_original(1)
    assert len(chat.sent) == (where == "result")


async def test_an_approved_tool_resumes_in_an_old_chat(chat: Chat) -> None:
    call = {"name": "lookup", "id": "call_new", "args": {"text": "업무"}}
    asked = await chat.ask(chat.graph(AIMessage("", tool_calls=[call]), review=True))
    chat.assert_model_saw_no_original(1)
    [waiting] = asked["__interrupt__"]
    resumed = chat.graph(AIMessage("끝났습니다."), review=True)
    answer = Command(resume={waiting.id: {"decisions": [{"type": "approve"}]}})
    state = await resumed.ainvoke(answer, chat.config, durability="sync")
    assert state["messages"][-1].content == "끝났습니다." and chat.sent == ["업무"]
    chat.assert_model_saw_no_original(1)


async def test_another_worker_recovers_the_turn_from_its_checkpoint(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = chat.graph(AIMessage("unused"))

    def crash(*_: Any, **__: Any) -> Any:
        raise ConnectionResetError

    with monkeypatch.context() as lost:
        lost.setattr(_RecordingModel, "_generate", crash)
        with pytest.raises(ConnectionResetError):
            await chat.ask(graph)
    recovered = chat.graph(AIMessage("이어서 마쳤습니다."))
    state = await recovered.ainvoke(None, chat.config, durability="sync")
    assert state["messages"][-1].content == "이어서 마쳤습니다."
    chat.assert_model_saw_no_original(1)


async def test_a_regenerated_answer_reads_the_hidden_history(chat: Chat) -> None:
    """Also when the new answer waits for an approval first."""
    saved = saved_content_policy(chat.policy)
    call = {"name": "lookup", "id": "call_new", "args": {"text": "업무"}}
    with saved_history_scope():
        history = [await safe_history_message(saved, OLD, direction="ingress")]
        graph = chat.graph(AIMessage("", tool_calls=[call]), review=True)
        asked = await graph.ainvoke(
            {"messages": Overwrite(history)}, chat.config, durability="sync"
        )
        chat.assert_model_saw_no_original(1)
        [waiting] = asked["__interrupt__"]
        resumed = chat.graph(AIMessage("다시 답합니다."), review=True)
        answer = Command(resume={waiting.id: {"decisions": [{"type": "approve"}]}})
        state = await resumed.ainvoke(answer, chat.config, durability="sync")
    assert state["messages"][-1].content == "다시 답합니다."
    chat.assert_model_saw_no_original(1)


@pytest.mark.parametrize(
    ("sources", "repeated"),
    [
        (("regenerate",), True),
        (("regenerate", "resume", "resume"), True),
        (("chat",), False),
        (("edit",), False),
        (("chat", "resume"), False),
    ],
)
async def test_which_runs_answer_a_saved_question(
    db: AsyncSession, sources: tuple[str, ...], repeated: bool
) -> None:
    context = await ensure_unit_scope(db, await override_get_current_user())
    conversation = await seed_conversation(db)
    run = None
    for source in sources:
        run = ConversationRun(
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=context.user_id,
            source=source,
            status="completed",
            is_active=False,
            parent_run_id=run.id if run else None,
        )
        db.add(run)
        await db.flush()
    assert run is not None
    assert await answers_saved_question(db, run) is repeated


async def test_only_saved_chat_messages_are_hidden_and_not_instructions(prepared: bool) -> None:
    chat = Chat(POLICY, prepared=prepared, original=True)
    graph = chat.graph(AIMessage("unused"))
    messages = [SystemMessage(f"담당자 {EMAIL}"), HumanMessage("질문", id=str(uuid4()))]
    with pytest.raises(GateRejected):
        await graph.ainvoke({"messages": messages}, chat.config, durability="sync")
    assert chat.model.seen == []


async def test_a_room_keeps_every_block() -> None:
    room = replace(MINIMUM, surface="room_text", action="block")
    assert saved_content_policy(room) is room


@pytest.mark.parametrize(
    ("ident", "readable"),
    [
        (OLD_ID, True),
        (OLD_ID.replace("-4bad-", "-7bad-"), True),
        (OLD_ID.replace("-4bad-", "-5bad-"), False),
        (OLD_ID.upper(), False),
        ("user-01012345678", False),
        (EMAIL, False),
        (RESIDENT, False),
    ],
)
async def test_only_a_random_id_of_an_earlier_question_needs_no_receipt(
    ident: str, readable: bool
) -> None:
    with pytest.raises(GateRejected):
        await checked_history_input_id(POLICY, ident, direction="ingress")
    with pytest.raises(GateRejected):
        await inspect_public_run_id(POLICY, ident)
    with saved_history_scope():
        if readable:
            assert await checked_history_input_id(POLICY, ident, direction="ingress") == ident
            return
        with pytest.raises(GateRejected):
            await checked_history_input_id(POLICY, ident, direction="ingress")


@pytest.mark.parametrize(
    ("run_id", "readable"),
    [
        ("1828c478-801c-4a53-b0c6-b54c626938eb", True),
        (OLD_ID, True),
        (OLD_ID.replace("-4bad-", "-5bad-"), False),
        ("run-01012345678", False),
        (EMAIL, False),
    ],
)
async def test_the_saved_events_of_an_accepted_run_are_published(
    run_id: str, readable: bool
) -> None:
    stream = RecipientPublication(POLICY, physical_id=str(uuid4()), public_id=run_id)
    frame = {"type": "RUN_STARTED", "threadId": str(uuid4()), "runId": run_id}
    if readable:
        [shown] = await stream.publish(frame, checked_row=True, discard_pending=False)
        assert shown["runId"] == run_id
        return
    with pytest.raises(GateRejected):
        await stream.publish(frame, checked_row=True, discard_pending=False)
