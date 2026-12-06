"""Mutation checks for the Rooms frontend source review."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from rooms_contract.source_inventory_frontend import (  # noqa: E402
    MANIFEST,
    ROOT,
    WIRE_SOURCE,
    inventory,
    scan_source,
)


@pytest.mark.parametrize("row", json.loads(MANIFEST.read_text()), ids=lambda row: row["expression"])
def test_each_reviewed_expression_detects_a_changed_origin(row: dict) -> None:
    file, expression = row["file"], row["expression"]
    original = (ROOT / file).read_text()
    pattern = re.escape(expression).replace(r"\ ", r"\s+")
    # Some complete statements also occur inside a different reviewed conditional.
    match = re.search(rf"^[ \t]*{pattern}[ \t]*$", original, re.MULTILINE) or re.search(
        pattern, original
    )
    if match:
        # A union or chained lookup may span several lines in the real source.
        changed = re.sub(
            r"'room'|source|Source|run_path|room_id|assignment_id|conversationId|conversation_id|conversations"
            r"|isRoomApprovalNotification|projects|mroom1|mctl1|threadId|roomId|runId|assignmentId"
            r"|avatarRef|isRoomAuthorAvatarRef|ref\.startsWith|\bref\b|checkScope|checkItem"
            r"|subagentRunId|this\.store\.apply|item\.answer|approval\.approvalId|\bapprovalId\b"
            r"|receipt\.operation|clientRequestId|\borigin\b"
            r"|checkedGet|roomPath|readRoomPage|signalForOrgScope|store\.clear|resetGeneration|nextCursor|\[cursor\]",
            "mutatedOrigin",
            match[0],
            count=1,
        )
        mutated = original[: match.start()] + changed + original[match.end() :]
    else:
        # Wire fields are qualified by interface, since several are named "source".
        span = next(
            match.span(2)
            for match in WIRE_SOURCE.finditer(original)
            if f"{match[1]}.{match[2].strip()}" == expression
        )
        mutated = original[: span[0]] + "mutatedOrigin: string" + original[span[1] :]
    assert original != mutated
    assert scan_source(mutated, file=file)[expression] == row.get("count", 1) - 1


def test_added_file_inverted_comparison_and_duplicate_are_rejected(tmp_path: Path) -> None:
    root = tmp_path
    source = root / "frontend/src/shared/history.ts"
    source.parent.mkdir(parents=True)
    expression = "return history?.source === 'independent_job'"
    source.write_text(expression)
    manifest = root / "review.json"
    manifest.write_text(
        json.dumps(
            [
                {
                    "file": "frontend/src/shared/history.ts",
                    "expression": expression,
                    "rooms": "Reject private room conversations in ordinary chat.",
                }
            ]
        )
    )
    assert len(inventory(root, manifest)) == 1
    for mutation in [
        expression.replace("===", "!=="),
        expression + "\n" + expression,
        "",
    ]:
        source.write_text(mutation)
        with pytest.raises(ValueError, match="Frontend source inventory changed"):
            inventory(root, manifest)
    source.write_text(expression)
    source.with_name("new.tsx").write_text("return ['room'].includes(conversation.source)")
    with pytest.raises(ValueError, match=r"new\.tsx"):
        inventory(root, manifest)


def test_multiline_reversed_alias_and_comments() -> None:
    expressions = scan_source(
        """const channel = envelope.conversation_source
        if ('room' !==
            channel) deny()
        if (run_path
            === 'chat') validate()
        switch (source) {
          case 'chat': break
        }
        /* if (history.source === 'ui') leak() */
        // if (source === 'room') leak()
        if (model.kind === 'chat') selectModel()
        """
    )
    assert "if ('room' !== channel) deny()" in expressions
    assert "if (run_path === 'chat') validate()" in expressions
    assert "case 'chat': break" in expressions
    assert not any("leak()" in key or "selectModel()" in key for key in expressions)


@pytest.mark.parametrize(
    "expression",
    [
        "await agent.submitQueuedInput(input, strategy, receipt)",
        "import { agents } from '@/lib/api/conversation-run-inputs'",
        "return fetch(`/api/conversations/${thread}/ag-ui/runs`)",
        "const privateId = payload.hidden_conversation_id",
        "if (action.submission_source !== approvedOrigin) return",
    ],
)
def test_room_modules_review_ordinary_chat_paths_and_submission_origin(expression: str) -> None:
    assert expression in scan_source(expression, file="frontend/src/features/rooms/submit.ts")
    assert expression not in scan_source(expression, file="frontend/src/features/models/card.ts")


@pytest.mark.parametrize(
    ("valid", "crossed"),
    [
        ("run.threadId === this.store.roomId", "run.threadId === this.runId"),
        ("this.store.assignmentId === content.id", "this.store.assignmentId !== content.id"),
        ("receipt.clientRequestId !== requestId", "receipt.clientRequestId === requestId"),
        ("checkScope(this.store, data)", "checkScope(otherStore, data)"),
        ("this.store.apply(this.changes, data.cursor)", "this.store.apply([], data.cursor)"),
    ],
)
def test_wrong_room_subscription_or_receipt_cannot_keep_a_reviewed_entry(
    valid: str, crossed: str
) -> None:
    file = "frontend/src/lib/ag-ui/room-observation.ts"
    assert scan_source(valid, file=file)[valid] == 1
    assert valid not in scan_source(crossed, file=file)


def test_an_unrecognized_approval_source_changes_the_whole_union() -> None:
    declaration = "export type ApprovalSource =\n  | 'chat'\n  | 'room'"
    assert scan_source(declaration) != scan_source(declaration + "\n  | 'unreviewed'")
