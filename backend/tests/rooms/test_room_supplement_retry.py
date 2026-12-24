"""A follow-up that went out with an unusable answer goes out again with the next request."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langchain.agents.middleware import AgentMiddleware, ModelRetryMiddleware
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tools.room_question import room_ask_user
from app.chat_recovery.fence import run_fence_scope
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.room_model_supplements import supplement_reply_digest
from app.models.room_supplement import RoomSupplement
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_retry_versions import _send, scene
from tests.rooms.test_room_runtime_dispatch_guard import _ScriptedProvider
from tests.rooms.test_room_supplement_dispatch_revocation import start_pending_supplement

__all__ = ["scene"]

FOLLOWUP = "Include the second estimate."
LATER = "Then explain the forecast."
CUT = {"finish_reason": "length"}
QUESTION = {"name": "ask_user", "args": {"question": "Which"}, "id": "call_cut"}


def _cut_call() -> AIMessage:
    return AIMessage(content="", id="first", tool_calls=[QUESTION], response_metadata=CUT)


def _blank(ident: str, reason: str) -> AIMessage:
    return AIMessage(content="", id=ident, response_metadata={"finish_reason": reason})


async def _run(
    scene: DirectWork,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    replies: list[Any],
    *outer: AgentMiddleware[Any, Any, Any],
    retries: int = 1,
) -> tuple[dict[str, Any] | Exception, list[list[Any]], list[RoomSupplement], UUID]:
    """The run's end, the requester's words in each provider call, and the stored follow-ups."""
    room, policy, fence, cfg = await start_pending_supplement(scene, client, monkeypatch)
    guard = RoomCallGuard.for_config(cfg)
    assert guard is not None and cfg.model_id is not None and room.run_id is not None
    seen: list[list[Any]] = []

    class Provider(_ScriptedProvider):
        async def _agenerate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append([m.content for m in messages if m.type == "human"])
            reply = replies[len(seen) - 1]
            if not isinstance(reply, (AIMessage, Exception)):
                reply = await reply(room)
            if isinstance(reply, Exception):
                raise reply
            self.reply = lambda: reply
            return await super()._agenerate(messages, *args, **kwargs)

    model = guard.model(Provider(responses=[], reply=lambda: AIMessage("")), UUID(cfg.model_id))
    config = {
        "configurable": {
            "thread_id": str(room.conversation_id),
            "moldy_run_id": str(room.run_id),
        }
    }
    end: dict[str, Any] | Exception
    with run_fence_scope(fence), chat_model_build(policy, room=room):
        graph = build_agent(
            model,
            [room_ask_user],
            "Answer the requester",
            middleware=[*outer, EmptyContentRetryMiddleware(max_retries=retries)],
            checkpointer=InMemorySaver(),
        )
        question = {"messages": [HumanMessage("Summarize the draft", id="ask")]}
        try:
            end = await graph.ainvoke(question, config, durability="sync")
        except Exception as error:  # noqa: BLE001 - the tests check which error it is
            end = error
    async with TestSession() as db:
        rows = await db.scalars(select(RoomSupplement).order_by(RoomSupplement.sequence_no))
        return end, seen, list(rows.all()), room.run_id


def _confirmed(rows: list[RoomSupplement], run_id: UUID, reply_id: str) -> bool:
    return all(
        row.dispatched_model_call_id is not None
        and row.confirmed_reply_digest
        == supplement_reply_digest(run_id, row.dispatched_model_call_id, reply_id)
        for row in rows
    )


@pytest.mark.parametrize(
    "first",
    [_cut_call(), _blank("first", "length"), _blank("first", "stop")],
    ids=["cut call", "blank at the limit", "blank"],
)
async def test_a_followup_reaches_the_answer_after_an_unusable_one(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, first: AIMessage
) -> None:
    end, seen, rows, run_id = await _run(
        scene, client, monkeypatch, [first, AIMessage("Both estimates.", id="second")]
    )
    assert isinstance(end, dict), end
    assert end["messages"][-1].content == "Both estimates."
    assert [call.count(FOLLOWUP) for call in seen] == [1, 1]
    assert len(rows) == 1 and _confirmed(rows, run_id, "second")


async def test_a_followup_sent_meanwhile_goes_out_with_the_repeated_one(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def blank_while_the_requester_writes(room: Any) -> AIMessage:
        accepted = await _send(
            client,
            scene,
            "room_followup",
            uuid4(),
            assignmentId=str(room.assignment_id),
            text=LATER,
        )
        assert accepted.get("assignmentId") == str(room.assignment_id), accepted
        return _blank("first", "length")

    end, seen, rows, run_id = await _run(
        scene,
        client,
        monkeypatch,
        [blank_while_the_requester_writes, AIMessage("Both, and the forecast.", id="second")],
    )
    assert isinstance(end, dict), end
    assert seen[0].count(LATER) == 0
    assert seen[1][-2:] == [FOLLOWUP, LATER]
    assert len(rows) == 2 and _confirmed(rows, run_id, "second")
    assert len(seen) == 2


async def test_two_blank_answers_still_settle_the_followup(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    end, seen, rows, run_id = await _run(
        scene, client, monkeypatch, [_blank("first", "stop"), _blank("second", "stop")]
    )
    assert isinstance(end, dict), end
    assert len(seen) == 2 and _confirmed(rows, run_id, "second")


async def test_a_blank_answer_that_is_not_asked_again_settles_the_followup(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    end, seen, rows, run_id = await _run(
        scene, client, monkeypatch, [_blank("first", "stop")], retries=0
    )
    assert isinstance(end, dict), end
    assert len(seen) == 1 and _confirmed(rows, run_id, "first")


async def test_two_answers_cut_at_the_limit_say_so(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    end, seen, _, _ = await _run(
        scene, client, monkeypatch, [_cut_call(), _blank("second", "length")]
    )
    assert isinstance(end, OutputLimitError) and len(seen) == 2


async def test_a_followup_whose_send_failed_never_goes_out_again(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whether a request that failed on the way reached the provider is unknown."""
    retry = ModelRetryMiddleware(
        max_retries=1, initial_delay=0, on_failure="error", retry_on=(ConnectionError,)
    )
    replies = [_blank("first", "length"), ConnectionError("lost")]
    end, seen, rows, _ = await _run(scene, client, monkeypatch, replies, retry)
    assert isinstance(end, GateRejected) and end.reason is GateReason.INVALID_ADMISSION
    assert len(seen) == 2 and rows[0].confirmed_reply_digest is None
