"""An approval asked before a library upgrade can still be answered after it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from tests.agent_runtime import saved_approval

_FIXTURES = Path(__file__).parent / "fixtures"
_FIRST = _FIXTURES / "saved_approval_deepagents_0_7_43.json"
_AFTER_DEPOSIT = _FIXTURES / "saved_approval_after_deposit_deepagents_0_7_43.json"
_KEPT = sorted({_FIRST, _AFTER_DEPOSIT, *_FIXTURES.glob("saved_approval_*.json")})


def _deposit_receipts(messages: list[Any]) -> list[tuple[str | None, Any]]:
    return [
        (message.id, message.content)
        for message in messages
        if isinstance(message, ToolMessage) and message.tool_call_id == "deposit"
    ]


@pytest.mark.parametrize("path", _KEPT, ids=[path.stem for path in _KEPT])
@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        ({"type": "approve"}, [7]),
        ({"type": "reject"}, []),
        ({"type": "edit", "edited_action": {"name": "charge", "args": {"amount": 5}}}, [5]),
    ],
    ids=["approve", "reject", "edit"],
)
async def test_an_earlier_approval_is_answered_once(
    path: Path, decision: dict[str, Any], expected: list[int]
) -> None:
    saved_approval.charged.clear()
    agent = saved_approval.agent(saved_approval.load(path))
    before = await agent.aget_state(saved_approval.CONFIG)
    assert before.interrupts, "the kept chat must still wait for its approval"
    [action] = before.interrupts[0].value["action_requests"]
    assert (action["name"], action["args"]) == ("charge", {"amount": 7})
    receipts = _deposit_receipts(before.values["messages"])
    if path.name.startswith("saved_approval_after_deposit_"):
        assert [content for _, content in receipts] == ["charged 3"], (
            "Regenerate with python -m tests.agent_runtime.saved_approval <file>"
        )

    await agent.ainvoke(
        Command(resume={"decisions": [decision]}), saved_approval.CONFIG, durability="sync"
    )

    after = await agent.aget_state(saved_approval.CONFIG)
    assert saved_approval.charged == expected
    assert not after.next and after.values["messages"][-1].text == "처리했습니다"
    assert _deposit_receipts(after.values["messages"]) == receipts
    kept = [message.id for message in before.values["messages"]]
    assert [message.id for message in after.values["messages"]][: len(kept)] == kept
