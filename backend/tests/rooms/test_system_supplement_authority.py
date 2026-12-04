"""Keep the immutable participant receipt and the physical provider spend bound to their sources."""

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "backend/app"
sys.path.insert(0, str(ROOT / "scripts"))

from rooms_contract.system_scan import named_calls, scope_nodes, source_function  # noqa: E402


@pytest.mark.parametrize(
    ("field", "expected", "substitution"),
    [
        ("id", "scope.target_id", "command.client_request_id"),
        ("requester_user_id", "actor.user_id", "attempt.agent_id"),
        ("member_period_id", "scope.member_period_id", "actor.org_id"),
        ("receipt_id", "receipt.id", "command.client_request_id"),
        ("assignment_id", "attempt.id", "attempt.task_id"),
        ("body", "text", "command.text"),
        (
            "body_digest",
            "admitted_room_text_digest(scope, prepared.proof)",
            "receipt.request_digest",
        ),
        ("placement", "delivery.placement", "prepared.delivery.placement"),
        ("sequence_no", "scope.followup_sequence", "attempt.attempt_no"),
    ],
)
def test_supplement_insert_uses_the_locked_admission(
    field: str, expected: str, substitution: str
) -> None:
    function = source_function(APP, "services.room_followups.apply_room_followup")
    [insert] = named_calls(function.body, "RoomSupplement")
    [argument] = [keyword for keyword in insert.keywords if keyword.arg == field]
    original = ast.dump(ast.parse(expected, mode="eval").body)
    assert ast.dump(argument.value) == original
    argument.value = ast.parse(substitution, mode="eval").body
    assert ast.dump(argument.value) != original


def _reserved_fields(branch: ast.If) -> dict[str, str]:
    return {
        ast.unparse(target): ast.unparse(node.value)
        for node in scope_nodes(branch.body)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "row"
    }


def test_only_an_unspent_provider_send_can_write_a_dispatch_receipt() -> None:
    function = source_function(
        APP, "conversation_gate.room_model_supplements.reserve_locked_supplements"
    )
    branch = next(
        node
        for node in scope_nodes(function.body)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "row.dispatched_run_id is None"
    )
    expected = {
        "row.dispatched_run_id": "room.run_id",
        "row.dispatched_model_call_id": "send.call_id",
        "row.dispatched_at": "now",
    }
    assert _reserved_fields(branch) == expected
    [spend] = [
        node
        for node in branch.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "row.dispatched_run_id"
    ]
    spend.value = ast.parse("row.source_run_id", mode="eval").body
    assert _reserved_fields(branch) != expected


@pytest.mark.parametrize(
    "model", ["RoomCommandReceipt", "RoomAssignment", "RoomRequest", "RoomMessage"]
)
def test_queued_supplement_with_an_incomplete_witness_reaches_the_verifier(model: str) -> None:
    # The reader verifies every selected row. An inner join would hide the bad instruction
    # and let the remaining instructions through as a successful partial delivery.
    function = source_function(APP, "conversation_gate.room_supplements._sources")

    def retained() -> set[str]:
        return {ast.unparse(call.args[0]) for call in named_calls(function.body, "outerjoin")}

    assert model in retained()
    [join] = [
        call
        for call in named_calls(function.body, "outerjoin")
        if ast.unparse(call.args[0]) == model
    ]
    assert isinstance(join.func, ast.Attribute)
    join.func.attr = "join"
    assert model not in retained()
