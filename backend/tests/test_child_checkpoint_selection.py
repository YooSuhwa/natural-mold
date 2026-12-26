from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Interrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.services.conversation_resume_checkpoint_args import (
    REDACTED_PLACEHOLDER,
    RedactedResumeArgsUnavailable,
    restore_redacted_resume_payload,
)
from app.services.conversation_resume_types import (
    ResumePayload,
    SubmittedInterruptResponse,
    ThreadInterrupt,
)
from app.services.thread_branch_service import build_message_tree, checkpoint_exists
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context


class Checkpoints:
    def __init__(self, thread: str) -> None:
        self.thread = thread
        self.frames: dict[str, SimpleNamespace] = {}
        self.unavailable = False

    def save(
        self,
        namespace: str,
        ident: str,
        *,
        tasks: dict[str, Interrupt] | None = None,
        messages: list[Any] | None = None,
        parents: dict[str, str] | None = None,
    ) -> None:
        self.frames[namespace] = SimpleNamespace(
            config={
                "configurable": {
                    "thread_id": self.thread,
                    "checkpoint_ns": namespace,
                    "checkpoint_id": ident,
                }
            },
            metadata={CHECKPOINT_TENANT_KEY: str(TEST_TENANT_ID), "parents": parents or {}},
            parent_config=None,
            checkpoint={"id": ident, "channel_values": {"messages": messages or []}},
            pending_writes=[
                (task, "__interrupt__", [slot]) for task, slot in (tasks or {}).items()
            ],
        )

    async def aget_tuple(self, config: dict[str, Any]) -> SimpleNamespace | None:
        if self.unavailable:
            raise RuntimeError("checkpoint unavailable")
        where = config["configurable"]
        if where["thread_id"] != self.thread:
            return None
        return self.frames.get(where.get("checkpoint_ns", ""))


@pytest.mark.parametrize("selected", [None, "child"])
async def test_a_newer_child_is_neither_the_chat_history_nor_a_selectable_branch(
    selected: str | None,
) -> None:
    class ChildFirstHistory(Checkpoints):
        async def alist(self, config: dict[str, Any]) -> AsyncIterator[SimpleNamespace]:
            where = config["configurable"]
            for namespace, frame in self.frames.items():
                if (
                    where["thread_id"] == self.thread
                    and where.get("checkpoint_ns", namespace) == namespace
                ):
                    yield frame

    saved = ChildFirstHistory("conversation")
    saved.save(
        "tools:task",
        "child",
        messages=[
            HumanMessage(id="instruction", content="하위 작업 지시"),
            AIMessage(id="progress", content="중간 답변"),
        ],
    )
    saved.save(
        "",
        "root",
        messages=[
            HumanMessage(id="question", content="질문"),
            AIMessage(id="answer", content="최종 답변"),
        ],
    )
    tree = await build_message_tree(saved, saved.thread, selected)
    assert tree.active_checkpoint_id == "root"
    assert [node.message.content for node in tree.nodes] == ["질문", "최종 답변"]
    assert all(node.branch_total is None for node in tree.nodes)
    assert await checkpoint_exists(saved, saved.thread, "root")
    assert not await checkpoint_exists(saved, saved.thread, "child")


def _action(token: str, visible: Any = None) -> dict[str, Any]:
    return {"name": "send", "args": {"token": token, "to": [{"selected": visible}]}}


def _slot(ident: str, *actions: dict[str, Any]) -> Interrupt:
    return Interrupt(id=ident, value={"action_requests": list(actions)})


async def _edit(
    db: AsyncSession,
    conversation: Conversation,
    selected: str,
    *,
    others: tuple[str, ...] = (),
    size: int = 1,
) -> list[str]:
    pending: list[ThreadInterrupt] = [
        {
            "id": ident,
            "ns": [],
            "value": {"action_requests": [_action(REDACTED_PLACEHOLDER) for _ in range(size)]},
        }
        for ident in (*others, selected)
    ]
    response = {
        "decisions": [
            {
                "type": "edit",
                "edited_action": {"args": {"token": REDACTED_PLACEHOLDER, "text": "수정"}},
            }
            for _ in range(size)
        ]
    }
    restored = await restore_redacted_resume_payload(
        db=db,
        context=unit_context(conversation.user_id),
        conversation=conversation,
        resume=ResumePayload(
            {selected: response}, selected, (SubmittedInterruptResponse(selected, (), response),)
        ),
        pending_interrupts=pending,
    )
    assert restored.keys() == {selected}
    actions = [item["edited_action"] for item in restored[selected]["decisions"]]
    assert all(action["name"] == "send" and action["args"]["text"] == "수정" for action in actions)
    return [action["args"]["token"] for action in actions]


async def test_edit_follows_each_nested_approval_without_listing_the_thread(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await seed_conversation(db)
    saved = Checkpoints(str(conversation.id))
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saved)
    saved.save("", "root", tasks={key: _slot(key, _action("root")) for key in ("left", "right")})
    for key in ("left", "right"):
        namespace = f"tools:{key}"
        saved.save(
            namespace, key, tasks={"inner": _slot(key, _action("outer"))}, parents={"": "root"}
        )
        saved.save(
            f"{namespace}|tools:inner",
            f"leaf-{key}",
            tasks={"ask": _slot(key, _action(f"value-{key}"))},
            parents={namespace: key},
        )

    saved.unavailable = True
    with pytest.raises(RedactedResumeArgsUnavailable):
        await _edit(db, conversation, "right", others=("left",))
    saved.unavailable = False
    assert await _edit(db, conversation, "right", others=("left",)) == ["value-right"]
    assert await _edit(db, conversation, "left", others=("right",)) == ["value-left"]


@pytest.mark.parametrize(
    "mismatch", ["parent", "tenant", "thread", "namespace", "checkpoint", "interrupt"]
)
async def test_a_disconnected_child_cannot_supply_masked_values(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    mismatch: str,
) -> None:
    conversation = await seed_conversation(db)
    saved = Checkpoints(str(conversation.id))
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saved)
    saved.save("", "root", tasks={"agent": _slot("card", _action("parent-value"))})
    saved.save(
        "tools:agent",
        "child",
        tasks={
            "ask": _slot("other" if mismatch == "interrupt" else "card", _action("other-value"))
        },
        parents={"": "root"},
    )
    leaf = saved.frames["tools:agent"]
    if mismatch == "parent":
        leaf.metadata["parents"][""] = "old-root"
    elif mismatch == "tenant":
        leaf.metadata[CHECKPOINT_TENANT_KEY] = "other-tenant"
    elif mismatch != "interrupt":
        field = {
            "thread": "thread_id",
            "namespace": "checkpoint_ns",
            "checkpoint": "checkpoint_id",
        }[mismatch]
        leaf.config["configurable"][field] = "unrelated"
    with pytest.raises(RedactedResumeArgsUnavailable):
        await _edit(db, conversation, "card")


@pytest.mark.parametrize(
    ("selected", "visible", "by_id", "expected"),
    [
        ((0,), (True, 1), False, ["first"]),
        ((1,), (True, 1), False, ["second"]),
        ((0,), (False, 0), False, ["first"]),
        ((1,), (False, 0), False, ["second"]),
        ((0, 1), (1, 1), False, ["first", "second"]),
        ((1,), (1, 1), True, ["second"]),
        ((1,), (1, 1.0), False, None),
    ],
)
async def test_only_identifiable_calls_restore_in_decision_order(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    selected: tuple[int, ...],
    visible: tuple[Any, Any],
    by_id: bool,
    expected: list[str] | None,
) -> None:
    conversation = await seed_conversation(db)
    saved = Checkpoints(str(conversation.id))
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saved)
    message = AIMessage(
        content="",
        tool_calls=[
            {"name": "send", "id": f"call-{i}", "args": _action(token, visible[i])["args"]}
            for i, token in enumerate(("first", "second"))
        ],
    )
    actions = [
        {
            **_action(REDACTED_PLACEHOLDER, visible[i]),
            **({"tool_call_id": f"call-{i}"} if by_id else {}),
        }
        for i in selected
    ]
    saved.save("", "root", tasks={"ask": _slot("card", *actions)}, messages=[message])
    if expected is None:
        with pytest.raises(RedactedResumeArgsUnavailable):
            await _edit(db, conversation, "card")
    else:
        assert await _edit(db, conversation, "card", size=len(selected)) == expected
