from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agent_runtime import saved_documents as chat
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY
from app.guardrails.pinning import _from_snapshot
from tests.test_guardrail_approval import RRN, RULES
from tests.test_guardrail_middleware import _model


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["current", "legacy", "sensitive", "ordinary"])
async def test_private_revision_decision_is_stable_on_resume(monkeypatch, mode):
    calls = []

    @tool
    def revise_saved_document(after: str) -> str:
        """Save a revision."""
        calls.append(after)
        return "saved"

    monkeypatch.setattr(chat.settings, "artifact_revisions", True)
    monkeypatch.setattr(chat.settings, "document_editor_enabled", True)
    monkeypatch.setattr(chat, "revision_tools", lambda *_: [revise_saved_document])
    actor, thread = uuid4(), str(uuid4())
    pinned = _from_snapshot({} if mode == "legacy" else {"document_edits": "versioned"})
    cfg = SimpleNamespace(
        org_context=SimpleNamespace(user_id=actor),
        user_id=str(actor),
        credential_subject_user_id=None,
        thread_id=thread,
        run_path="chat",
        runtime_profile="standard",
        runtime_policy=LEGACY_RUNTIME_POLICY,
        room_execution=None,
        guardrail_rules=RULES if mode in {"sensitive", "ordinary"} else None,
        guardrail_resolved=True,
        legacy_document_approval=pinned.legacy_document_approval,
        tool_risk=None,
    )
    value = RRN if mode == "sensitive" else "관측지별 예약 실적"
    model = _model(
        AIMessage(
            content="",
            tool_calls=[
                {"name": chat.EDIT, "args": {"after": value}, "id": "doc", "type": "tool_call"}
            ],
        ),
        AIMessage(content="확인"),
    )
    saver = MemorySaver()

    def build():
        stack, policy = chat.tools_for(cast(chat.AgentConfig, cfg), str(uuid4()), False, None)
        return build_agent(
            model, [], "test", middleware=stack, interrupt_on=policy, checkpointer=saver
        )

    config = {"configurable": {"thread_id": thread}}
    agent = build()
    await agent.ainvoke({"messages": [{"role": "user", "content": "이 제목만 바꿔 줘"}]}, config)
    state = await agent.aget_state(config)
    if mode in {"ordinary", "current"}:
        assert not state.interrupts
        assert calls == [value]
        return
    assert calls == []
    [pending] = state.interrupts
    assert pending.value["action_requests"][0]["name"] == chat.EDIT
    resumed = build()
    await resumed.ainvoke(Command(resume={"decisions": [{"type": "reject"}]}), config)
    assert calls == []
    assert not (await resumed.aget_state(config)).interrupts
