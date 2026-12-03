"""A room handoff must construct and forward authority for the same persisted work."""

import ast
import csv
import sys
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "backend/app"
sys.path.insert(0, str(ROOT / "scripts"))

from rooms_contract.system_proofs import (  # noqa: E402
    AUTHORITY_CALLS,
    FORWARD_SECTIONS,
    FORWARDED,
    ProofCall,
    matching_uses,
    proof_calls,
    proof_invocations,
)
from rooms_contract.system_scan import (  # noqa: E402
    inspect_app,
    source_function,
)


def reviewed_proofs() -> dict[str, list[ProofCall]]:
    result = defaultdict(list)
    with (ROOT / "scripts/rooms_contract/system_proofs.tsv").open(encoding="utf-8") as file:
        rows = csv.reader(file, delimiter="\t")
        next(rows)
        for owner, function, arguments, use in rows:
            result[owner].append(ProofCall(function, arguments, use))
    return dict(result)


REVIEWED = reviewed_proofs()


def test_proof_sections_cannot_overwrite_other_consumers() -> None:
    assert len(FORWARDED) == sum(map(len, FORWARD_SECTIONS))


def test_all_room_proof_callers_have_reviewed_row_bindings() -> None:
    owners = {owner for owner, symbols in inspect_app(APP).items() if symbols & AUTHORITY_CALLS}
    assert owners == set(REVIEWED)


@pytest.mark.parametrize("owner", REVIEWED)
def test_room_proof_uses_the_reviewed_physical_key_and_result(owner: str) -> None:
    function = source_function(APP, owner)
    assert proof_calls(function.body) == sorted(REVIEWED[owner])


@pytest.mark.parametrize(
    ("owner", "target"),
    sorted({(owner, row.function) for owner, rows in REVIEWED.items() for row in rows}),
)
def test_proof_is_required_for_the_reviewed_physical_row(owner: str, target: str) -> None:
    function = source_function(APP, owner)
    calls = [node for node, edge in proof_invocations(function.body) if edge.function == target]
    assert calls
    for call in calls:
        # Other guards and the consumer remain present in both mutations. Each
        # constructor must be independently required at its own call site.
        constructor = call.func
        call.func = ast.Name(id="resolve_private_actor", ctx=ast.Load())
        assert proof_calls(function.body) != sorted(REVIEWED[owner])
        call.func = constructor

        original = call.args[1]
        call.args[1] = ast.Name(id="other_assignment_or_actor", ctx=ast.Load())
        assert proof_calls(function.body) != sorted(REVIEWED[owner])
        call.args[1] = original


@pytest.mark.parametrize(
    ("owner", "consumer"),
    [(owner, expr) for owner, expressions in FORWARDED.items() for expr in expressions],
)
def test_replacing_the_verified_input_to_the_consumer_fails(owner: str, consumer: str) -> None:
    function = source_function(APP, owner)
    uses = matching_uses(function.body, consumer)
    assert uses, f"{owner} no longer forwards its proof to {consumer}"
    for use in uses:
        # Preserve functions, models, constants and the DB; change one input or closure value.
        callees = {call.func for call in ast.walk(use) if isinstance(call, ast.Call)}
        values = [
            node
            for node in ast.walk(use)
            if isinstance(node, ast.Name)
            and node.id.islower()
            and node.id != "db"
            and node not in callees
        ]
        fields = [(value, "id") for value in values] or [
            (node, "attr")
            for node in ast.walk(use)
            if isinstance(node, ast.Attribute) and node not in callees
        ]
        assert fields
        for value, field in fields:
            original = getattr(value, field)
            setattr(value, field, "unverified_actor")
            assert len(matching_uses(function.body, consumer)) == len(uses) - 1
            assert proof_calls(function.body) == sorted(REVIEWED.get(owner, []))
            setattr(value, field, original)


def test_only_the_persisted_resolver_can_issue_a_room_execution_context() -> None:
    issuers = {
        owner
        for owner, symbols in inspect_app(APP).items()
        if "issue:room_execution_context" in symbols
    }
    assert issuers == {"authz.room_execution_scope._resolve"}


def test_a_held_command_cannot_skip_the_original_message_gate() -> None:
    owner = "services.room_work_commands.advance_room_work_command"
    work = source_function(APP, owner)
    for branch in ast.walk(work):
        if isinstance(branch, ast.If) and ast.unparse(branch.test) == (
            "command.status in {'held', 'ready'}"
        ):
            # The call and all its original arguments remain. Only ready commands
            # would be checked after this change, so a deferred held retry is uncovered.
            branch.test = ast.parse("command.status == 'ready'", mode="eval").body
            break
    else:
        pytest.fail("The command recovery no longer checks held and ready attempts together")
    assert proof_calls(work.body) != sorted(REVIEWED[owner])
