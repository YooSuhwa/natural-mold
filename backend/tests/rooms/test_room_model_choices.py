"""A native Room question carries ordered, inspected choices through the tool checkpoint."""

import json
from collections.abc import Iterator
from dataclasses import replace
from uuid import UUID, uuid4

import httpx
import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tools.room_question import room_ask_user
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.conversation_gate.room_model_tools import allowed_room_tools
from app.conversation_gate.room_question_fields import checked_room_question_args
from app.guardrails.middleware import Guard
from app.guardrails.rules import Rule, RuleSet, Stage
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_pending_checkpoint import decode_pending_checkpoint
from tests.conftest import TestSession
from tests.rooms.test_room_model_questions import _authority


@pytest.fixture
def run_secret() -> Iterator[str]:
    value = "synthetic-choice-credential"
    token = set_run_secrets({value})
    try:
        yield value
    finally:
        reset_run_secrets(token)


@pytest.mark.parametrize(
    ("selected", "block_at"),
    [
        ("Revised", None),
        ("Unlisted", None),
        ("Revised", "tool_args"),
        ("Revised", "output"),
        ("Revised", "llm_send"),
    ],
)
async def test_native_single_choice_obeys_option_and_policy_at_each_boundary(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    selected: str,
    run_secret: str,
    block_at: Stage | None,
) -> None:
    room = await _authority(db, controls=True)
    assert isinstance(room.run_id, UUID)
    for module in (
        "app.conversation_gate.model_middleware",
        "app.conversation_gate.room_model_materials",
        "app.conversation_gate.room_model_supplements",
    ):
        monkeypatch.setattr(f"{module}.tenant_session", lambda actor: TestSession())
    policy = GatePolicy(room.tenant_id, "off", surface="room_text", output_hold="complete")
    store = InMemorySaver()
    thread_id, run_id = str(room.conversation_id), str(room.run_id)
    config: RunnableConfig = {"configurable": {"thread_id": thread_id, "moldy_run_id": run_id}}
    saver = ProtectedCheckpointSaver(store, policy, thread_id=thread_id, run_id=run_id)
    owner = claim_run_owner(await db.get_one(ConversationRun, room.run_id), "room-choices")
    await db.commit()

    contact = " choice@example.org" if block_at else ""
    args = {
        "question": "Which version should I use?",
        "options": [f"Original {run_secret}{contact}", "Revised"],
    }
    inspected = {**args, "options": [f"Original {REDACTED_SENSITIVE_FIELD}{contact}", "Revised"]}
    guard = None
    if block_at:
        rule = Rule(
            "choice-email", ("common",), frozenset([block_at]), "block", frozenset(["EMAIL"])
        )
        guard = Guard(RuleSet("room-choice", 1, (rule,)), room.tenant_id)
    chosen = "Revised"
    requests: list[dict] = []

    def provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        assert not body.get("stream")
        (advertised,) = body["tools"]
        assert advertised["function"]["name"] == "ask_user"
        assert "options" in advertised["function"]["parameters"]["properties"]
        if len(requests) == 1:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_summary_format",
                        "type": "function",
                        "function": {"name": "ask_user", "arguments": json.dumps(args)},
                    }
                ],
            }
            reason = "tool_calls"
        else:
            original_call = body["messages"][-2]["tool_calls"][0]
            assert json.loads(original_call["function"]["arguments"]) == inspected
            assert body["messages"][-1] == {
                "role": "tool",
                "content": chosen,
                "tool_call_id": original_call["id"],
            }
            message = {"role": "assistant", "content": "Summary ready"}
            reason = "stop"
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-summary",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o",
                "choices": [{"index": 0, "message": message, "finish_reason": reason}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http_client:
        model = ChatOpenAI(
            model="gpt-4o",
            base_url="http://provider.invalid/v1",
            http_async_client=http_client,
            api_key=SecretStr("scripted"),
            max_retries=0,
            metadata={"moldy_provider": "openai"},
        )
        with chat_model_build(policy, room=room):
            graph = build_agent(
                model, [room_ask_user], "Write a summary", checkpointer=saver, guard=guard
            )
        saver.bind_graph(graph)
        with run_fence_scope(owner):
            start = graph.ainvoke({"messages": [HumanMessage("Summarize the document")]}, config)
            if block_at in ("tool_args", "output"):
                with pytest.raises(GateRejected) as denied:
                    await start
                assert denied.value.reason == GateReason.POLICY_BLOCKED
                assert len(requests) == 1
                assert (await graph.aget_state(config)).interrupts == ()
                for table in (store.storage, store.writes, store.blobs):
                    assert "choice@example.org" not in repr(table)
                return
            await start
            (slot,) = (await graph.aget_state(config)).interrupts
            assert slot.value == {"type": "ask_user", **inspected}
            checkpoint = await store.aget_tuple(config)
            assert checkpoint is not None
            pending = decode_pending_checkpoint(checkpoint)
            assert pending is not None and pending.native_prompt_values == {slot.id: slot.value}
            for table in (store.storage, store.writes, store.blobs):
                assert run_secret not in repr(table)
            assert len(requests) == 1
            decision = Command(
                resume={slot.id: {"decisions": [{"type": "respond", "message": selected}]}}
            )
            if selected != chosen or block_at == "llm_send":
                with pytest.raises(GateRejected) as denied:
                    await graph.ainvoke(decision, config)
                assert len(requests) == 1
                if block_at == "llm_send":
                    assert denied.value.reason == GateReason.POLICY_BLOCKED
                return
            actual = await graph.ainvoke(decision, config)
    assert len(requests) == 2 and actual["messages"][-1].content == "Summary ready"
    (returned,) = [entry for entry in actual["messages"] if isinstance(entry, ToolMessage)]
    assert (returned.name, returned.tool_call_id, returned.content) == (
        "ask_user",
        "call_summary_format",
        chosen,
    )


@pytest.mark.parametrize(
    "options", [["only"], ["same", "same "], ["a", {"label": "b"}], [str(i) for i in range(33)]]
)
async def test_malformed_room_choice_sets_are_rejected_before_storage(options: list) -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    with pytest.raises(GateRejected):
        await checked_room_question_args(
            policy, {"question": "Choose", "options": options}, direction="egress"
        )


async def test_two_distinct_secrets_cannot_become_the_same_visible_choice() -> None:
    options = ["synthetic-room-secret-one", "synthetic-room-secret-two"]
    token = set_run_secrets(options)
    try:
        with pytest.raises(GateRejected) as denied:
            await checked_room_question_args(
                GatePolicy(uuid4(), "off", surface="room_text"),
                {"question": "Choose", "options": options},
                direction="egress",
            )
        assert denied.value.reason == GateReason.POLICY_BLOCKED
    finally:
        reset_run_secrets(token)


async def test_question_choices_follow_published_supported_modes(db: AsyncSession) -> None:
    room = await _authority(db, controls=True)
    policy = GatePolicy(room.tenant_id, "off", surface="room_text")
    args = {"question": "Which?", "options": ["One", "Two"]}
    for supported in (policy, replace(policy, mode="observe")):
        assert allowed_room_tools(supported, room, [room_ask_user]) == [room_ask_user]
        assert await checked_room_question_args(supported, args, direction="egress") == args
    locked = CompanyMinimum("egress", ("common",), ("EMAIL",), "block")
    for closed in (
        replace(policy, mode="enforce"),
        replace(policy, mode="observe", minimums=(locked,)),
        replace(policy, prohibit_original=True),
        replace(policy, required_detector="kr_model"),
    ):
        assert allowed_room_tools(closed, room, [room_ask_user]) == []
        with pytest.raises(GateRejected) as denied:
            await checked_room_question_args(closed, args, direction="egress")
        assert denied.value.reason == GateReason.UNSUPPORTED_FIELD
