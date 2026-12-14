from __future__ import annotations

from copy import deepcopy

import pytest

from app.services.artifacts import document_order


def grid():
    body = [
        ("장소", "인원", "비고"),
        ("동", "1,200", "A"),
        ("서", "300", "B"),
        ("남", "90", "C"),
        ("북", "300", "D"),
        ("합계", "1,890", "계"),
    ]
    return [
        {
            "index": n * 100 + r * 3 + c,
            "kind": "cell",
            "table": n,
            "page": n,
            "row": r,
            "column": c,
            "value": v,
        }
        for n in (2, 3)
        for r, row in enumerate(body, 1)
        for c, v in enumerate(row, 1)
    ]


def test_sort_moves_whole_rows_stably_without_touching_other_pages_or_totals():
    fields = grid()
    prior = deepcopy(fields)
    changes = document_order.changes(fields, 3, 3, "인원", "ascending")
    assert prior == fields
    patches = {change["index"]: change["after"] for change in changes}
    assert all(306 < i < 319 for i in patches)
    actual = [patches.get(f["index"], f["value"]) for f in fields if f["page"] == 3]
    assert actual == [
        "장소",
        "인원",
        "비고",
        "남",
        "90",
        "C",
        "서",
        "300",
        "B",
        "북",
        "300",
        "D",
        "동",
        "1,200",
        "A",
        "합계",
        "1,890",
        "계",
    ]


@pytest.mark.parametrize("error", ["page", "header", "missing", "duplicate", "mixed", "split"])
def test_reject_ambiguous_or_unsafe_sort(error):
    rows = grid()
    if error == "missing":
        rows.pop(-7)
    if error == "duplicate":
        rows[-18]["value"] = "인원"
    if error == "mixed":
        rows[-8]["value"] = "12원"
    if error == "split":
        rows[-4]["page"] = 4
    with pytest.raises(
        ValueError, match="Unknown table|Ambiguous header|Unsupported dimensions|Mixed units"
    ):
        document_order.changes(
            rows,
            2 if error == "page" else 3,
            3,
            "누락" if error == "header" else "인원",
            "descending",
        )


def test_saved_documents_are_private_and_writes_always_require_approval(monkeypatch):
    from types import SimpleNamespace
    from typing import cast
    from uuid import uuid4

    from app.agent_runtime import saved_documents as chat

    actor = uuid4()
    cfg = cast(
        chat.AgentConfig,
        SimpleNamespace(
            org_context=SimpleNamespace(user_id=actor),
            user_id=str(actor),
            credential_subject_user_id=None,
            thread_id=str(uuid4()),
            run_path="chat",
            runtime_profile="standard",
            runtime_policy=SimpleNamespace(source="legacy_compat"),
            room_execution=None,
        ),
    )
    monkeypatch.setattr(chat.settings, "artifact_revisions", True)
    monkeypatch.setattr(chat.settings, "document_editor_enabled", True)
    run = str(uuid4())
    layers, rules = chat.tools_for(cfg, run, False, None)
    assert {t.name for t in layers[0].tools} == {"inspect_saved_document", "revise_saved_document"}
    assert rules == {"revise_saved_document": {"allowed_decisions": ["approve", "reject"]}}
    assert not chat.enabled_for(cfg, run, True)
    assert not chat.enabled_for(cfg, None, False)
    for attr, disallowed in (
        ("credential_subject_user_id", str(uuid4())),
        ("room_execution", object()),
        ("runtime_profile", "custom"),
        ("run_path", "workflow"),
        (
            "runtime_policy",
            SimpleNamespace(
                source="stored",
                effective=SimpleNamespace(filesystem=SimpleNamespace(mode="read_only")),
            ),
        ),
    ):
        old = getattr(cfg, attr)
        setattr(cfg, attr, disallowed)
        assert not chat.enabled_for(cfg, run, False)
        setattr(cfg, attr, old)
