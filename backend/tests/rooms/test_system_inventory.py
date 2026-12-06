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
    CONNECTIONS,
    CONTINUATIONS,
    CONTROLS,
    ENTRIES,
    EXECUTION,
    FILE_VERSION_READER,
    HANDOFFS,
    JOURNAL,
    OUTPUTS,
    SUPPLEMENTS,
    TIMELINE,
    inspect_app,
    module_symbols,
    source_function,
    violations,
)


@pytest.fixture(scope="module")
def observed() -> dict[str, set[str]]:
    return inspect_app(ROOT / "backend/app")


def test_system_entries_have_explicit_room_decisions(observed: dict[str, set[str]]) -> None:
    sections = (
        EXECUTION,
        CONTINUATIONS,
        JOURNAL,
        OUTPUTS,
        TIMELINE,
        CONTROLS,
        SUPPLEMENTS,
        CONNECTIONS,
    )
    assert len(ENTRIES) == sum(map(len, sections))
    assert violations(observed) == []
    assert CHAT_JOBS == (
        "conversation.run",
        "conversation.run@v2",
        "conversation.run@v3",
        "conversation.room.run@v1",
        "conversation.room.run@v2",
        "conversation.room.run@v3",
        "conversation.room.run@v4",
        "conversation.room.run@v5",
        "conversation.room.run@v6",
    )


@pytest.mark.parametrize("owner", sorted(ENTRIES))
def test_each_handoff_detects_a_bypassed_source_entry(owner: str) -> None:
    # Disable the actual function body in a parsed copy. An unrelated helper in the
    # same file must not satisfy any of the missing checks.
    function = source_function(ROOT / "backend/app", owner)
    function.body = [ast.Pass()]
    tree = ast.Module(body=[function], type_ignores=[])
    actual = module_symbols(tree, owner.rsplit(".", 1)[0])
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


@pytest.mark.parametrize(
    ("imports", "statement", "model"),
    [
        ("from app.models import RoomEvent as Event", "db.add(Event())", "RoomEvent"),
        (
            "from app.models.room_journal import RoomEvent as Event\n"
            "from sqlalchemy import insert as store",
            "await db.execute(store(Event))",
            "RoomEvent",
        ),
        (
            "import app.models.room_journal as tables",
            "await db.execute(tables.RoomCommandReceipt.__table__.update())",
            "RoomCommandReceipt",
        ),
        (
            "from sqlalchemy import text",
            "await db.execute(text('UPDATE public.room_command_receipts SET result = NULL'))",
            "RoomCommandReceipt",
        ),
    ],
)
def test_new_journal_writers_require_their_own_review(
    imports: str, statement: str, model: str
) -> None:
    tree = ast.parse(f"{imports}\nasync def on_row(db):\n    {statement}")
    assert violations(module_symbols(tree, "other"), {}) == [
        f"other.on_row: unclassified write:{model}"
    ]


def test_scanning_journal_rows_or_returning_the_work_receipt_is_not_a_write() -> None:
    tree = ast.parse(
        "from app.models.room_journal import RoomEvent\n"
        "from app.services.room_work_commands import RoomCommandReceipt\n"
        "async def read(db):\n"
        "    rows = await db.scalars(select(RoomEvent))\n"
        "    return RoomCommandReceipt(rows)\n"
    )
    assert violations(module_symbols(tree, "other"), {}) == []


@pytest.mark.parametrize(
    ("imports", "callback"),
    [
        ("from app.services.room_file_publications import published_version as read", "read"),
        ("from . import room_file_publications as files", "files.published_version"),
        ("import app.services.room_file_publications as files", "files.published_version"),
    ],
)
def test_version_reader_imports_and_callbacks_require_review(imports: str, callback: str) -> None:
    tree = ast.parse(f"{imports}\nasync def schedule(queue):\n    queue.add({callback})")
    assert violations(module_symbols(tree, "services.other"), {}) == [
        f"services.other.schedule: unclassified {FILE_VERSION_READER}"
    ]


def test_unrelated_published_version_is_not_a_room_file_reader() -> None:
    tree = ast.parse("async def prepare(document):\n    return document.published_version")
    assert violations(module_symbols(tree, "services.other"), {}) == []
