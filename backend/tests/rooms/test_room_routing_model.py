"""Only the server's candidates and tasks can be selected by a routing model."""

import json
from uuid import UUID

import pytest

from app.services.room_routing_model import validated_choice

A, B, TASK = (UUID(int=i) for i in (1, 2, 3))


@pytest.mark.parametrize(
    ("kind", "agent", "task", "confidence", "expected"),
    [
        ("suggest", A, None, "high", "suggest"),
        ("assign", A, None, "high", "assign"),
        ("assign", B, None, "high", "clarify"),
        ("assign", A, TASK, "high", "clarify"),
        ("assign", A, None, "low", "clarify"),
        ("existing_task", A, TASK, "high", "existing_task"),
        ("existing_task", A, B, "high", "clarify"),
        ("no_action", None, None, "high", "no_action"),
        ("invented", A, None, "high", "clarify"),
    ],
)
def test_verdict_scope(
    kind: str, agent: UUID | None, task: UUID | None, confidence: str, expected: str
) -> None:
    raw = json.dumps(
        {
            "kind": kind,
            "candidate_id": agent and str(agent),
            "task_id": task and str(task),
            "confidence": confidence,
        }
    )
    assert validated_choice(raw, {A}, {TASK: A}).kind == expected


@pytest.mark.parametrize("raw", ["", "not JSON", '{"free_form":"private model text"}', "[" * 2049])
def test_malformed_output_never_selects_a_target(raw: str) -> None:
    result = validated_choice(raw, {A}, {TASK: A})
    assert result.kind == "clarify"
    assert result.candidate is None
    assert result.task is None


def test_single_json_fence_preserves_validation_and_rejects_surrounding_prose() -> None:
    raw = json.dumps(
        {"kind": "assign", "candidate_id": str(A), "task_id": None, "confidence": "high"}
    )
    fenced = f"```json\n{raw}\n```"
    assert validated_choice(fenced, {A}, {}).candidate == A
    assert validated_choice(fenced, {B}, {}).candidate is None
    for invalid in [f"Answer: {fenced}", fenced + " extra", fenced + "\n" + fenced]:
        assert validated_choice(invalid, {A}, {}).kind == "clarify"
