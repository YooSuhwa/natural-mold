"""Source inventory of durable handoffs. Room execution requires separate runtime tests."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from app.conversation_runs.site import CHAT_JOBS

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from rooms_contract.system_scan import (  # noqa: E402
    CONTINUATIONS,
    ENTRIES,
    EXECUTION,
    HANDOFFS,
    inspect_app,
    module_symbols,
    scope_nodes,
    violations,
)


@pytest.fixture(scope="module")
def observed() -> dict[str, set[str]]:
    return inspect_app(ROOT / "backend/app")


def test_system_entries_have_explicit_room_decisions(observed: dict[str, set[str]]) -> None:
    assert not EXECUTION.keys() & CONTINUATIONS.keys()
    assert violations(observed) == []
    assert CHAT_JOBS == ("conversation.run", "conversation.run@v2", "conversation.run@v3")


@pytest.mark.parametrize("owner", sorted(ENTRIES))
def test_each_handoff_detects_a_bypassed_source_entry(owner: str) -> None:
    # Disable the actual function body in a parsed copy. An unrelated helper in the
    # same file must not satisfy any of the missing checks.
    parts = owner.split(".")
    app = ROOT / "backend/app"
    path = next(
        path
        for end in range(1, len(parts))
        if (path := app.joinpath(*parts[:end]).with_suffix(".py")).is_file()
    )
    module = ".".join(path.relative_to(app).with_suffix("").parts)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    body = tree.body
    for part in owner.removeprefix(f"{module}.").split("."):
        node = next(
            child
            for child in scope_nodes(body)
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and child.name == part
        )
        body = node.body
    body[:] = [ast.Pass()]
    actual = module_symbols(tree, module)
    hooks = sorted(ENTRIES[owner][1].split())
    assert violations({owner: actual[owner]}, {owner: ENTRIES[owner]}) == [
        f"{owner}: missing {', '.join(hooks)}"
    ]


@pytest.mark.parametrize("target", sorted(HANDOFFS))
def test_new_persisted_entry_is_detected_after_import_rename(target: str) -> None:
    source = f"from app.services.worker import {target} as deliver\n"
    source += "async def on_retry(row_id):\n    await deliver(row_id)\n"
    entries = module_symbols(ast.parse(source), "new_worker")
    assert violations(entries, {}) == [f"new_worker.on_retry: unclassified {target}"]


@pytest.mark.parametrize(
    ("statement", "hook"),
    [
        ('await facade_attr("launch_claimed_input")(row_id)', "launch_claimed_input"),
        (
            "queue.add_task(worker.dispatch_next_for_conversation, row_id)",
            "dispatch_next_for_conversation",
        ),
        ("registry.register(registry.JobType(EXTRA, run_again))", "job:EXTRA/run_again"),
    ],
)
def test_new_dynamic_callback_or_job_requires_review(statement: str, hook: str) -> None:
    tree = ast.parse(f"async def on_row(row_id):\n    {statement}")
    entries = module_symbols(tree, "new_worker")
    assert violations(entries, {}) == [f"new_worker.on_row: unclassified {hook}"]
