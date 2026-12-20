"""Protected web prompts must remain actionable on the stream and after reload."""

from typing import Any, Literal
from uuid import uuid4

import pytest
from ag_ui.core import Interrupt

from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.publication import RecipientPublication
from app.conversation_gate.snapshot import protect_snapshot
from app.conversation_gate.web_content import checked_interrupt
from app.schemas.ag_ui_snapshot import AgUiSnapshot

pytestmark = pytest.mark.asyncio

_URI = "https://json-schema.org/draft/2020-12/schema"
_REQUEST = {
    "action_requests": [{"name": "execute_in_skill", "args": {"command": "build"}}],
    "review_configs": [
        {
            "action_name": "execute_in_skill",
            "allowed_decisions": ["approve", "reject"],
            "skill_plan": "private-reference",
            "skill_call_id": "private-call",
        }
    ],
}


def _public(value: dict[str, Any]) -> dict[str, Any]:
    return Interrupt.model_validate({"id": "a" * 32, **interrupt_fields(value)}).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )


@pytest.mark.parametrize("action", ["block", "redact"])
@pytest.mark.parametrize(
    "value", [_REQUEST, {"type": "ask_user", "question": "계속할까요?"}, {"type": "auth_required"}]
)
async def test_public_answer_schema_survives_stream_and_snapshot(
    value: dict[str, Any], action: Literal["block", "redact"]
) -> None:
    policy = GatePolicy(uuid4(), "enforce", action=action, surface="web_chat")
    item = _public(value)
    assert item["responseSchema"]["$schema"] == _URI
    assert "private-call" not in str(item) and "private-reference" not in str(item)
    run = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    thread = "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    publication = RecipientPublication(policy, physical_id=run, public_id=run)
    [frame] = await publication.publish(
        {
            "type": "RUN_FINISHED",
            "threadId": thread,
            "runId": run,
            "outcome": {"type": "interrupt", "interrupts": [item]},
        },
        checked_row=True,
        discard_pending=False,
    )
    snapshot = AgUiSnapshot.model_validate(
        {"threadId": thread, "interruptRunId": run, "interrupts": [item]}
    )
    restored = await protect_snapshot(snapshot, policy)
    [saved] = restored.interrupts
    assert frame["outcome"]["interrupts"] == [item]
    assert saved.model_dump(mode="json", by_alias=True, exclude_none=True) == item


@pytest.mark.parametrize("location", ["changed", "nested", "message", "metadata", "unrelated"])
async def test_only_the_exact_protocol_dialect_is_preserved(location: str) -> None:
    item = _public(_REQUEST)
    if location == "changed":
        item["responseSchema"]["$schema"] = _URI + "?v=other"
    elif location == "nested":
        item["responseSchema"]["properties"]["decisions"]["$schema"] = _URI
    elif location == "message":
        item["message"] = _URI
    elif location == "metadata":
        item["metadata"]["moldy"]["action_requests"][0]["args"]["command"] = _URI
    else:
        item["reason"] = "unrelated"
    with pytest.raises(GateRejected):
        await checked_interrupt(
            GatePolicy(uuid4(), "enforce", action="block", surface="web_chat"), item
        )
    masked = await checked_interrupt(GatePolicy(uuid4(), "enforce", surface="web_chat"), item)
    if location in ("changed", "unrelated"):
        assert _URI not in str(masked)
    else:
        assert masked["responseSchema"].pop("$schema") == _URI
        assert _URI not in str(masked)
