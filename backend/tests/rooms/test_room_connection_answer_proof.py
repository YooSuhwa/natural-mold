"""Only the native pre-call connection wait can accept a Room connection answer."""

from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from langgraph.types import Interrupt
from pydantic import ValidationError

from app.agent_runtime.runtime.connection_guard_policy import CredentialState, GuardedTool
from app.agent_runtime.streaming import _interrupt_to_standard_chunk
from app.approvals.room_native_connection import from_native_connection, product_connection
from app.approvals.service import PendingInterrupt
from app.conversation_gate.policy import GatePolicy
from app.exceptions import AppError
from app.schemas.room_connection_answer import RoomConnectionAnswer
from app.services.ag_ui_pending_checkpoint import decode_pending_checkpoint
from app.services.room_connection_answer import connection_answer_fields
from tests.authz.f07_support import ME, Ledger, calls, guard, plain_tool, respond, run_graph

_TOOL = "naver_search_news"
_POLICY = GatePolicy(uuid4(), "off", surface="room_text", output_hold="complete")


@dataclass
class SavedSlot:
    native: Interrupt
    normalized: dict[str, Any]
    task_id: str


@pytest.fixture(scope="module")
async def slots() -> tuple[SavedSlot, SavedSlot]:
    credential_id = str(uuid4())
    ledger = Ledger(states={credential_id: CredentialState("expired", ME, "naver_search", True)})
    tool = GuardedTool(
        _TOOL, "tool", _TOOL, credential_id, "per_user", str(_POLICY.tenant_id), str(uuid4()), ME
    )
    run = run_graph(
        [calls(_TOOL)], [plain_tool(ledger, _TOOL)], [guard(ledger, guarded={_TOOL: tool})]
    )

    async def read_slot(result: dict[str, Any]) -> SavedSlot:
        [native] = result["__interrupt__"]
        saved = await run.agent.checkpointer.aget_tuple(run.config)
        pending = decode_pending_checkpoint(saved)
        assert pending is not None
        [entry] = pending.interrupts
        assert entry["id"] == native.id and entry["ns"] == []
        return SavedSlot(native, entry["value"], pending.root_task_ids[native.id])

    first = await read_slot(await run.start())
    second = await read_slot(await run.resume({first.native.id: respond("retry")}))
    assert not ledger.ran
    return first, second


def test_retried_guard_rotates_the_physical_slot_and_invalidates_the_old_answer(
    slots: tuple[SavedSlot, SavedSlot],
) -> None:
    first, second = slots
    assert second.task_id == first.task_id
    assert second.native.id != first.native.id == second.native.value["auth_request_id"]
    for attempt, slot in enumerate(slots, start=1):
        source = from_native_connection(
            slot.native.id,
            slot.normalized,
            [],
            slot.native.value,
            task_id=slot.task_id,
            policy=_POLICY,
        )
        assert source is not None
        assert product_connection(source).interrupt_id == slot.native.id
        for action in ("retry", "skip", "cancel"):
            answer = RoomConnectionAnswer.model_validate(
                {"kind": "connection", "action": action, "attempt": attempt}
            )
            assert connection_answer_fields(answer, source) == {
                "action": action,
                "attempt": attempt,
            }
        if attempt == 2:
            stale = RoomConnectionAnswer(kind="connection", action="skip", attempt=1)
            with pytest.raises(AppError):
                connection_answer_fields(stale, source)


def test_payload_or_journal_namespace_alone_cannot_prove_the_native_guard(
    slots: tuple[SavedSlot, SavedSlot],
) -> None:
    first, _ = slots
    ident, raw = first.native.id, first.native.value
    assert (
        from_native_connection(
            ident, first.normalized, [], raw, task_id=str(uuid4()), policy=_POLICY
        )
        is None
    )
    assert (
        from_native_connection(
            ident, first.normalized, ["subagent"], raw, task_id=first.task_id, policy=_POLICY
        )
        is None
    )
    second = slots[1]
    assert (
        from_native_connection(
            ident,
            {**second.normalized, "interrupt_id": ident},
            [],
            second.native.value,
            task_id=second.task_id,
            policy=_POLICY,
        )
        is None
    )
    with pytest.raises(AppError):
        product_connection(PendingInterrupt(ident, first.normalized, ()))


@pytest.mark.parametrize(
    "mutation",
    ["approval", "raw_root_field", "item_field", "other_tool", "owner", "bool_attempt"],
)
def test_an_unreviewed_or_extended_native_cell_has_no_connection_proof(
    slots: tuple[SavedSlot, SavedSlot], mutation: str
) -> None:
    first, _ = slots
    ident = first.native.id
    raw = dict(first.native.value)
    [item] = raw["items"]
    if mutation == "approval":
        raw = {
            "action_requests": [{"name": _TOOL, "args": item}],
            "review_configs": [{"action_name": _TOOL, "allowed_decisions": ["respond"]}],
        }
    elif mutation == "raw_root_field":
        raw["interrupt_id"] = ident
    elif mutation == "item_field":
        raw["items"] = [{**item, "return_fields": ["credential_id"]}]
    elif mutation == "other_tool":
        raw["items"] = [{**item, "resource_name": "other_tool", "tool_names": ["other_tool"]}]
    elif mutation == "owner":
        raw["items"] = [{**item, "fixable_by": "owner"}]
    else:
        raw["attempt"] = True
    normalized = _interrupt_to_standard_chunk(ident, raw)
    assert normalized is not None
    assert (
        from_native_connection(ident, normalized, [], raw, task_id=first.task_id, policy=_POLICY)
        is None
    )


@pytest.mark.parametrize("change", [{"reason": "auth_needed"}, {"attempt": True}, {"attempt": 1.0}])
def test_modified_normalized_return_cannot_authorize_an_unchanged_cell(
    slots: tuple[SavedSlot, SavedSlot], change: dict[str, object]
) -> None:
    first, _ = slots
    normalized = {**first.normalized, **change}
    assert (
        from_native_connection(
            first.native.id,
            normalized,
            [],
            first.native.value,
            task_id=first.task_id,
            policy=_POLICY,
        )
        is None
    )


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "text"},
        {"action": "approve"},
        {"attempt": True},
        {"attempt": 0},
        {"attempt": 513},
        {"attempt": "1"},
        {"attempt": 1.0},
        {"text": "unreviewed response"},
    ],
)
def test_connection_answer_has_only_a_typed_action_and_positive_integer_attempt(
    change: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        RoomConnectionAnswer.model_validate(
            {"kind": "connection", "action": "retry", "attempt": 1, **change}
        )
