"""Private chat contracts that the Rooms ingress, worker and reader cannot inherit."""

import ast
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.config import settings
from app.conversation_gate.ingress import admit_unenforced
from app.conversation_gate.policy import GatePolicy, GateScope
from app.conversation_runs.sources import web_input_path
from app.guardrails.pinning import admission_policy_for_input, pin_admission_guardrails
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.services.ag_ui_read_cursor import (
    CursorScope,
    InvalidReadCursor,
    frame_cursor,
    parse_cursor,
)
from app.services.ag_ui_read_target import cursor_scope_for, resolve_web_read_policy
from app.services.ag_ui_web_gate import prepare_web_intake
from tests.authz.unit_scope_fixture import unit_context
from tests.test_ag_ui_start import _wire

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from rooms_contract.gateway_inventory import EXPECTED, discover, gate_references  # noqa: E402

APP = Path(__file__).resolve().parents[2] / "app"


def test_every_gateway_reference_has_a_channel_decision() -> None:
    assert discover(APP) == EXPECTED


@pytest.mark.parametrize("symbol", sorted(EXPECTED))
def test_added_consumer_requires_an_explicit_decision(symbol: str) -> None:
    # A new module, aliased import and named constructor must all be discoverable.
    target = "renamed.from_context" if symbol == "GateScope" else "renamed"
    source = f"from existing import {symbol} as renamed\ndef new_owner():\n    return {target}()"
    assert gate_references("new_module", source) == {symbol: {"new_module:new_owner"}}
    assert "new_module:new_owner" not in EXPECTED[symbol]


@pytest.mark.parametrize(
    ("symbol", "owner"),
    [(symbol, owner) for symbol, owners in EXPECTED.items() for owner in sorted(owners)],
)
def test_removed_consumer_invalidates_the_inventory(symbol: str, owner: str) -> None:
    module, function = owner.split(":")
    source = (APP / f"{module}.py").read_text(encoding="utf-8")
    scope: ast.AST = ast.parse(source)
    for name in function.split("."):
        scope = next(
            child
            for child in ast.iter_child_nodes(scope)
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and child.name == name
        )
    assert isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
    # Mutate only the specified caller. Other functions may use the same gate.
    lines = source.splitlines(keepends=True)
    first, end = scope.lineno - 1, scope.end_lineno
    section = "".join(lines[first:end])
    assert symbol in section
    lines[first:end] = [section.replace(symbol, f"removed_{symbol}")]
    assert owner not in gate_references(module, "".join(lines)).get(symbol, set())


@pytest.mark.parametrize(
    ("source", "profile", "path"),
    [
        ("ui", "standard", "web_ingress"),
        ("draft", "standard", "web_ingress"),
        ("ui", "skill_builder", "other_web_ingress"),
        ("unknown", "standard", "other_web_ingress"),
    ],
)
def test_input_path_uses_conversation_source_and_runtime(
    source: str, profile: str, path: str
) -> None:
    assert web_input_path(source, profile) == path


@pytest.mark.parametrize("enabled", [False, True])
async def test_room_has_no_private_intake_or_private_read_policy(
    db: AsyncSession, enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", enabled)
    context = unit_context(uuid4())
    room = Conversation(
        id=uuid4(), tenant_id=context.tenant_id, org_id=context.org_id, source="room"
    )
    assert await prepare_web_intake(db, context, room, _wire(room.id)) == (None, False)
    assert await resolve_web_read_policy(db, room, context) == (False, None)


def test_legacy_queue_proof_restores_no_inspected_policy() -> None:
    context = unit_context(uuid4())
    scope = GateScope.from_context(context, uuid4(), "inbox", "chat", path="other_web_ingress")
    row = ConversationRunInput(
        conversation_id=scope.conversation_id, user_id=context.user_id, source="chat"
    )
    proof = admit_unenforced(scope, {"text": "old private input"})
    pin_admission_guardrails(row, proof)
    assert row.admission_inspection_status == "not_required"
    assert admission_policy_for_input(row, context) is None


def test_private_cursor_expires_on_changed_visibility_or_policy() -> None:
    thread = Conversation(id=uuid4())
    policy = GatePolicy(uuid4(), "enforce")
    visible = ChildVisibility(False, frozenset({"tool-one"}), frozenset())

    def scope(visibility: ChildVisibility, output: GatePolicy | None) -> CursorScope:
        return cursor_scope_for(
            thread,
            "public-run",
            None,
            "1",
            None,
            visibility,
            frozenset(),
            None,
            (),
            output_policy=output,
        )

    original = scope(visible, policy)
    cursor = frame_cursor(original, ordinal=1, frame=0, source_id="event", generation=None)
    assert parse_cursor(cursor, original).ordinal == 1
    for changed in (
        scope(replace(visible, tool_call_ids=frozenset()), policy),
        scope(visible, replace(policy, output_hold="complete")),
        scope(visible, None),
    ):
        with pytest.raises(InvalidReadCursor):
            parse_cursor(cursor, changed)
