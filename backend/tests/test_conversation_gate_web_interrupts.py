"""Protected web prompts must remain actionable on the stream and after reload."""

from typing import Any, Literal
from uuid import uuid4

import pytest
from ag_ui.core import Interrupt
from langgraph.checkpoint.serde.types import INTERRUPT
from langgraph.types import Interrupt as GraphInterrupt

from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
from app.agent_runtime.protocol_events import stored_protocol_event
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.native_fields import protect_native_fields
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.publication import RecipientPublication
from app.conversation_gate.snapshot import protect_snapshot
from app.conversation_gate.web_content import checked_interrupt, checked_web_channel
from app.schemas.ag_ui_snapshot import AgUiSnapshot

pytestmark = pytest.mark.asyncio

_URI = "https://json-schema.org/draft/2020-12/schema"
_CHILD = "child-83cb1727e1da32e5709fa7e0dd8c0194301706b8130bdac40b332661095b4803"
_SLOT = "4752919475efd233ff125eb44d307fe4"
_ACCOUNT = "10a3d6b2-aa05-411a-b271-5945795e8229"
_TOOL = "a997f351-754a-49cd-a5cf-edfa5a9196f0"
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
_CONNECTION: dict[str, Any] = {
    "type": "auth_required",
    "reason": "expired",
    "attempt": 1,
    "allowed_decisions": ["respond"],
    "auth_request_id": _SLOT,
    "items": [
        {
            "resource_type": "tool",
            "resource_id": _TOOL,
            "resource_name": "캘린더",
            "tool_names": ["create_event"],
            "fixable_by": "me",
            "credential_id": _ACCOUNT,
            "connect": {"kind": "oauth"},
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


@pytest.mark.parametrize("action", ["block", "redact"])
@pytest.mark.parametrize("value", [_REQUEST, _CONNECTION])
async def test_ids_that_look_like_a_number_keep_the_card_usable(
    value: dict[str, Any], action: Literal["block", "redact"]
) -> None:
    policy = GatePolicy(uuid4(), "enforce", action=action, surface="web_chat")
    item = {**_public(value), "subagentRunId": _CHILD}
    assert await checked_interrupt(policy, item) == item
    [stored] = await protect_native_fields(
        stored_protocol_event(
            method="input.requested",
            data={"namespace": [], "interrupt_id": _SLOT, "payload": value},
            seq=3,
            run_id=str(uuid4()),
            thread_id="thread",
        ),
        policy,
    )
    assert _public(stored["data"]["payload"]) == _public(value)


@pytest.mark.parametrize("number", [_CHILD, _ACCOUNT, _SLOT])
async def test_the_same_number_is_masked_where_a_person_or_model_wrote_it(number: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    item = _public(_REQUEST)
    item["message"] = number
    item["metadata"]["moldy"]["action_requests"][0]["args"]["command"] = number
    assert number not in str(await checked_interrupt(policy, item))


@pytest.mark.parametrize("number", ["010-1234-5678", "child-01012345678", "a" * 21 + "01012345678"])
async def test_only_an_id_the_server_makes_is_left_unchecked(number: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    item = {**_public(_CONNECTION), "subagentRunId": number}
    item["metadata"]["moldy"]["items"][0]["credential_id"] = number
    assert "1234" not in str(await checked_interrupt(policy, item))


async def _shown(policy: GatePolicy, value: dict[str, Any]) -> dict[str, Any]:
    """The card as the chat keeps it, which has to be the one that is sent out."""
    [kept] = await checked_web_channel(
        policy, INTERRUPT, [GraphInterrupt(value=value, id=_SLOT)], set()
    )
    assert await checked_interrupt(policy, _public(kept.value)) == _public(kept.value)
    return kept.value


@pytest.mark.parametrize("action", ["block", "redact"])
@pytest.mark.parametrize(
    ("scope", "shown"),
    [
        ("https://www.googleapis.com/auth/drive.readonly openid", True),
        ("api://moldy-wiki/.default", True),
        ("repo:status read_user", True),
        (None, True),
        ("mail kim@example.com", False),
        ("https://www.googleapis.com/auth/010-1234-5678", False),
        ("https://example.com/auth?user=kim", False),
        ("sk-ant-api03-" + "a1B2" * 12, False),
    ],
)
async def test_a_permission_is_asked_for_by_its_own_name(
    scope: str | None, shown: bool, action: Literal["block", "redact"]
) -> None:
    """The rest of the card stays usable when the name cannot be shown."""
    policy = GatePolicy(uuid4(), "enforce", action=action, surface="web_chat")
    [item] = _CONNECTION["items"]
    card = {**_CONNECTION, "reason": "scope_upgrade"}
    without = {**card, "items": [{**item, "connect": {"kind": "oauth"}}]}
    card["items"] = [{**item, "connect": {"kind": "oauth", "scope": scope}}]
    assert await _shown(policy, card) == (card if shown else without)
    sent = await checked_interrupt(policy, _public(card))
    assert (str(scope) in str(sent)) is shown


@pytest.mark.parametrize("action", ["block", "redact"])
@pytest.mark.parametrize(
    ("field", "value", "shown"),
    [
        ("destination", "https://mcp.example.com", True),
        ("destination", "http://10.0.0.5:9000", True),
        ("destination", "http://wiki_server:9000", True),
        ("account_label", "김철수 계정", True),
        ("account_label", "kim@example.com", False),
        ("account_label", "010-1234-5678", False),
    ],
)
async def test_an_approval_card_says_where_the_call_goes(
    field: str, value: str, shown: bool, action: Literal["block", "redact"]
) -> None:
    policy = GatePolicy(uuid4(), "enforce", action=action, surface="web_chat")
    [asked] = _REQUEST["action_requests"]
    kept = await _shown(policy, {**_REQUEST, "action_requests": [{**asked, field: value}]})
    assert kept["action_requests"] == [{**asked, field: value} if shown else asked]


@pytest.mark.parametrize(
    "asked",
    [
        {"destination": "https://mcp.example.com/v1/mcp"},
        {"destination": "https://mcp.example.com?key=1"},
        {"args": {"destination": "https://mcp.example.com"}},
        {"args": {"account_label": "kim@example.com"}},
        {"args": {"scope": "https://www.googleapis.com/auth/drive.readonly"}},
    ],
)
async def test_any_other_address_on_a_card_is_checked(asked: dict[str, Any]) -> None:
    """The model writes the arguments. The server writes only where a call goes."""
    value = {**_REQUEST, "action_requests": [{"name": "send", "args": {}, **asked}]}
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert "example" not in (kept := str(await _shown(policy, value)))
    assert "googleapis" not in kept
    with pytest.raises(GateRejected):
        await _shown(GatePolicy(uuid4(), "enforce", action="block", surface="web_chat"), value)
