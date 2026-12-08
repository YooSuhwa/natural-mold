from __future__ import annotations

import pytest

from app.schemas.skill_builder import JsonValue
from app.services.skill_evaluation_file_adapter import (
    SkillEvaluationFileAdapterError,
    normalize_evaluation_file_payload,
)


def test_normalizes_moldy_eval_file() -> None:
    payload: dict[str, JsonValue] = {
        "schema_version": 1,
        "name": "Smoke",
        "description": "Basic checks",
        "evals": [
            {
                "input": "Summarize this note.",
                "expected": {"contains": ["summary"]},
                "tags": ["smoke"],
                "metadata": {"priority": "high"},
            }
        ],
    }

    normalized = normalize_evaluation_file_payload(payload)

    assert normalized == {
        "schema_version": 1,
        "name": "Smoke",
        "description": "Basic checks",
        "evals": [
            {
                "input": "Summarize this note.",
                "expected": {"contains": ["summary"]},
                "tags": ["smoke"],
                "metadata": {"priority": "high", "source_schema": "moldy"},
            }
        ],
    }


def test_strips_execute_in_skill_from_moldy_eval_file_metadata() -> None:
    payload: dict[str, JsonValue] = {
        "evals": [
            {
                "input": "Run the smoke check.",
                "expected": "Safe result.",
                "metadata": {
                    "priority": "high",
                    "execute_in_skill": {"command": "python scripts/run.py"},
                },
            }
        ],
    }

    normalized = normalize_evaluation_file_payload(payload)

    # Then: portable metadata remains, but imported execution commands are removed.
    normalized_evals = normalized["evals"]
    assert isinstance(normalized_evals, list)
    normalized_case = normalized_evals[0]
    assert isinstance(normalized_case, dict)
    metadata = normalized_case["metadata"]
    assert isinstance(metadata, dict)
    assert metadata == {"priority": "high", "source_schema": "moldy"}


def test_normalizes_claude_skill_creator_eval_file() -> None:
    payload: dict[str, JsonValue] = {
        "skill_name": "meeting-notes",
        "evals": [
            {
                "id": "case-001",
                "prompt": "Extract action items from this meeting note.",
                "expected_output": "A table of owner, task, and due date.",
                "files": ["inputs/meeting-note.md"],
                "expectations": ["Includes all action items", "Preserves owners"],
                "tags": ["extraction"],
            }
        ],
    }

    normalized = normalize_evaluation_file_payload(payload)

    assert normalized == {
        "schema_version": 1,
        "name": "meeting-notes imported evals",
        "description": None,
        "evals": [
            {
                "input": "Extract action items from this meeting note.",
                "expected": "A table of owner, task, and due date.",
                "tags": ["extraction"],
                "metadata": {
                    "external_id": "case-001",
                    "files": ["inputs/meeting-note.md"],
                    "expectations": ["Includes all action items", "Preserves owners"],
                    "source_schema": "claude_skill_creator",
                },
            }
        ],
    }


def test_rejects_empty_eval_file() -> None:
    payload: dict[str, JsonValue] = {"evals": []}

    with pytest.raises(SkillEvaluationFileAdapterError, match="at least one case"):
        normalize_evaluation_file_payload(payload)


def test_rejects_eval_file_without_prompt_or_input() -> None:
    payload: dict[str, JsonValue] = {"evals": [{"expected": "A useful answer."}]}

    with pytest.raises(SkillEvaluationFileAdapterError, match="input or prompt"):
        normalize_evaluation_file_payload(payload)


def test_preserves_expectations_and_files_metadata() -> None:
    payload: dict[str, JsonValue] = {
        "skill_name": "research",
        "evals": [
            {
                "id": "near-miss",
                "prompt": {"task": "Compare sources"},
                "expected_output": {"format": "bullets"},
                "files": ["sources/a.md", "sources/b.md"],
                "expectations": [{"contains_citation": True}],
            }
        ],
    }

    normalized = normalize_evaluation_file_payload(payload)

    normalized_evals = normalized["evals"]
    assert isinstance(normalized_evals, list)
    normalized_case = normalized_evals[0]
    assert isinstance(normalized_case, dict)
    metadata = normalized_case["metadata"]
    assert isinstance(metadata, dict)
    assert metadata["external_id"] == "near-miss"
    assert metadata["files"] == ["sources/a.md", "sources/b.md"]
    assert metadata["expectations"] == [{"contains_citation": True}]
    assert metadata["source_schema"] == "claude_skill_creator"
