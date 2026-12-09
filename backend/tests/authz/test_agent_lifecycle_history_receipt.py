"""Contracts for preserving Task 7 history evidence before lane cleanup."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))

import postgres_test_runner  # noqa: E402

TASK7_NODE_ID = (
    "tests/integration/test_conversation_history_snapshot.py::"
    "test_retained_history_materializes_after_owner_membership_loss"
)


def _write_pytest_receipt(path: Path, selected_node_ids: list[str]) -> None:
    path.write_text(json.dumps({"selected_node_ids": selected_node_ids}), encoding="utf-8")


def _valid_history_receipt() -> dict[str, str | int | bool]:
    return {
        "manifest_id": "196ccdaa-1691-4dfe-81c7-9750d5cb3112",
        "checkpoint_count": 3,
        "event_count": 2,
        "checksum": "a" * 64,
        "secret_hits": 0,
        "source_agent_present": True,
        "owner_membership_status": "removed",
        "provider_invocations": 0,
    }


def test_task7_receipt_is_optional_when_history_node_was_not_selected(tmp_path: Path) -> None:
    pytest_receipt = tmp_path / "pytest-receipt.json"
    _write_pytest_receipt(pytest_receipt, ["tests/example.py::test_other"])

    captured = postgres_test_runner._capture_task7_history_receipt(
        tmp_path, pytest_receipt, child_succeeded=True
    )

    assert captured is None


def test_task7_receipt_is_required_after_selected_node_succeeds(tmp_path: Path) -> None:
    pytest_receipt = tmp_path / "pytest-receipt.json"
    _write_pytest_receipt(pytest_receipt, [TASK7_NODE_ID])

    with pytest.raises(RuntimeError, match="^task7_history_receipt_missing$"):
        postgres_test_runner._capture_task7_history_receipt(
            tmp_path, pytest_receipt, child_succeeded=True
        )


def test_task7_receipt_does_not_mask_selected_child_failure(tmp_path: Path) -> None:
    pytest_receipt = tmp_path / "pytest-receipt.json"
    _write_pytest_receipt(pytest_receipt, [TASK7_NODE_ID])

    captured = postgres_test_runner._capture_task7_history_receipt(
        tmp_path, pytest_receipt, child_succeeded=False
    )

    assert captured is None


def test_task7_receipt_rejects_malformed_selected_evidence(tmp_path: Path) -> None:
    pytest_receipt = tmp_path / "pytest-receipt.json"
    _write_pytest_receipt(pytest_receipt, [TASK7_NODE_ID])
    malformed = _valid_history_receipt() | {"secret_hits": 1}
    (tmp_path / "task7-conversation-history-receipt.json").write_text(
        json.dumps(malformed), encoding="utf-8"
    )

    with pytest.raises(RuntimeError, match="^task7_history_receipt_invalid$"):
        postgres_test_runner._capture_task7_history_receipt(
            tmp_path, pytest_receipt, child_succeeded=True
        )


def test_task7_receipt_rejects_invalid_json(tmp_path: Path) -> None:
    pytest_receipt = tmp_path / "pytest-receipt.json"
    _write_pytest_receipt(pytest_receipt, [TASK7_NODE_ID])
    (tmp_path / "task7-conversation-history-receipt.json").write_text("{invalid", encoding="utf-8")

    with pytest.raises(RuntimeError, match="^task7_history_receipt_invalid$"):
        postgres_test_runner._capture_task7_history_receipt(
            tmp_path, pytest_receipt, child_succeeded=True
        )


def test_task7_receipt_captures_only_secret_free_summary(tmp_path: Path) -> None:
    pytest_receipt = tmp_path / "pytest-receipt.json"
    _write_pytest_receipt(pytest_receipt, [TASK7_NODE_ID])
    receipt = _valid_history_receipt()
    (tmp_path / "task7-conversation-history-receipt.json").write_text(
        json.dumps(receipt), encoding="utf-8"
    )

    captured = postgres_test_runner._capture_task7_history_receipt(
        tmp_path, pytest_receipt, child_succeeded=True
    )

    assert captured == {
        "checkpoint_count": 3,
        "event_count": 2,
        "checksum": "a" * 64,
        "secret_hits": 0,
        "source_agent_present": True,
        "owner_membership_status": "removed",
        "provider_invocations": 0,
    }
