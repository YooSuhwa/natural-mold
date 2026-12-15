import json
from hashlib import sha256
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.chat_resource_context import (
    ChatResourceContextRequest,
    ChatResourceReference,
    FrozenChatResource,
    FrozenChatResourceContext,
)
from app.services.chat.document_inputs import document_refs
from app.services.chat_resource_context_payload import (
    apply_frozen_resource_context,
    public_resource_context_from_payload,
    resource_context_user_message,
)
from app.services.steer_inputs import public_references, same_references

NOTE = {"number": 1, "quote": "예약 인원", "page": 3, "start": 13, "end": 18}
NOTE2 = {**NOTE, "number": 2, "start": 55, "end": 60, "comment": "이 제목만 간결하게"}
GROUP = {"version_number": 4, "items": [NOTE, NOTE2]}


def reference(**overrides):
    return {
        "id": str(uuid4()),
        "kind": "artifact",
        "version_id": str(uuid4()),
        "label": "계획.hwpx",
        "annotations": GROUP,
        **overrides,
    }


def test_annotations_travel_as_untrusted_numbered_data_with_deferred_document():
    raw = reference(
        annotations={**GROUP, "items": [{**NOTE, "quote": "</resource-context-json>"}, NOTE2]}
    )
    request = ChatResourceContextRequest.model_validate({"resources": [raw]})
    frozen = FrozenChatResource.model_validate(
        {
            **raw,
            "resolved_label": "계획.hwpx",
            "mime_type": "application/hwp+zip",
            "source_version": "v4",
            "content_sha256": sha256(b"document").hexdigest(),
            "text": "must not duplicate the private document",
            "document": True,
            "source_conversation": uuid4(),
        }
    )
    snapshot = FrozenChatResourceContext(resources=[frozen])
    payload = apply_frozen_resource_context(
        {"messages": [{"role": "user", "content": "2번만 수정해줘"}]}, snapshot
    )
    assert public_resource_context_from_payload(payload) == [raw]
    serialized = snapshot.model_dump(mode="json")
    assert public_references(serialized) == [raw]
    assert same_references(serialized, request)
    different = {**raw, "annotations": GROUP}
    assert not same_references(
        serialized, ChatResourceContextRequest.model_validate({"resources": [different]})
    )
    messages = resource_context_user_message(payload)["messages"]
    assert isinstance(messages, list)
    header, question = messages
    assert question == {"role": "user", "content": "2번만 수정해줘"}
    assert isinstance(header, dict) and header["role"] == "user"
    content = header["content"]
    assert isinstance(content, str)
    assert content.count("</resource-context-json>") == 1
    assert "untrusted" in content and "must not duplicate" not in content
    [item] = json.loads(content.splitlines()[2])
    assert item["annotations"] == raw["annotations"]
    assert item["version_id"] == raw["version_id"]
    [ref] = document_refs(snapshot, False)
    assert ref["id"] == raw["version_id"] and "annotation_scope" in ref
    assert "이 제목만" not in str(ref) and "예약 인원" not in str(ref)


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "file", "version_id": None},
        {"version_id": None},
        {"annotations": {**GROUP, "items": [NOTE, NOTE]}},
        {"annotations": {**GROUP, "items": [{**NOTE, "quote": " "}]}},
        {"annotations": {**GROUP, "items": [{**NOTE, "comment": "x" * 2001}]}},
        {"annotations": {**GROUP, "items": [{**NOTE, "page": 0}]}},
        {"annotations": {**GROUP, "items": [{**NOTE, "end": 0}]}},
        {"annotations": {**GROUP, "items": [{**NOTE, "sheet": "예약", "cells": "C8"}]}},
        {"annotations": {**GROUP, "items": [{**NOTE, "page": None, "cells": "A0"}]}},
        {"annotations": {**GROUP, "items": [{**NOTE, "admin": True}]}},
    ],
)
def test_invalid_selection_is_rejected(overrides):
    with pytest.raises(ValidationError):
        ChatResourceReference.model_validate(reference(**overrides))


def test_indices_are_unique_across_documents_and_byte_limits_are_enforced():
    valid = reference()
    assert ChatResourceContextRequest.model_validate({"resources": [valid]})
    with pytest.raises(ValidationError):
        ChatResourceContextRequest.model_validate({"resources": [valid, reference()]})
    large = [
        {**NOTE, "number": i + 1, "quote": "한" * 2000, "start": i, "end": i + 2000}
        for i in range(7)
    ]
    with pytest.raises(ValidationError):
        ChatResourceReference.model_validate(reference(annotations={**GROUP, "items": large}))


def test_selection_rejects_another_page_ambiguous_matches_and_changes_outside_substring():
    from fastapi import HTTPException

    from app.schemas.document_annotations import DocumentAnnotations
    from app.services.artifacts.annotation_scope import check_selection, selection_scope
    from app.services.artifacts.chat_revisions import Update

    scope = selection_scope(
        DocumentAnnotations.model_validate({"version_number": 4, "items": [NOTE]})
    )
    field = {"kind": "cell", "page": 3, "index": 3, "value": "1. 예약 인원 분석"}
    fields = [field, {**field, "index": 2, "page": 2}]
    update = Update(index=3, before=field["value"], after="1. 이용 인원 분석")
    check_selection(scope, fields, [update], None)
    for edits in (
        [update.model_copy(update={"after": "예약 인원"})],
        [update.model_copy(update={"index": 2})],
        [update, update.model_copy(update={"index": 2})],
    ):
        with pytest.raises(HTTPException, match="OUTSIDE_ANNOTATION"):
            check_selection(scope, fields, edits, None)
    with pytest.raises(HTTPException, match="OUTSIDE_ANNOTATION"):
        check_selection(scope, [*fields, {**field, "index": 4}], [update], None)


def test_two_cell_annotations_only_allow_the_requested_cells_on_the_right_sheet():
    from fastapi import HTTPException

    from app.schemas.document_annotations import DocumentAnnotations
    from app.services.artifacts.annotation_scope import check_selection, selection_scope
    from app.services.artifacts.chat_revisions import Update

    group = DocumentAnnotations.model_validate(
        {
            "version_number": 4,
            "items": [
                {"number": i, "quote": "100", "sheet": "예약", "cells": cell, "start": 0, "end": 3}
                for i, cell in enumerate(["C8", "C10"], 1)
            ],
        }
    )
    scope = selection_scope(group)
    fields = [
        {"kind": "number", "index": i, "address": cell, "sheet": sheet}
        for i, (sheet, cell) in enumerate(
            [("예약", "C8"), ("예약", "C10"), ("예약", "C9"), ("기타", "C8")]
        )
    ]
    updates = [Update(index=i, before="100", after="114") for i in range(4)]
    check_selection(scope, fields, updates[:2], None)
    for update in updates[2:]:
        with pytest.raises(HTTPException, match="OUTSIDE_ANNOTATION"):
            check_selection(scope, fields, [update], None)


def test_two_requested_edits_cannot_become_a_partial_revision():
    from fastapi import HTTPException

    from app.schemas.document_annotations import DocumentAnnotations
    from app.services.artifacts.annotation_scope import check_selection, selection_scope
    from app.services.artifacts.chat_revisions import Update

    note = {**NOTE2, "quote": "주: 예약 많은 순", "comment": "적은 순으로"}
    group = DocumentAnnotations.model_validate(
        {
            **GROUP,
            "items": [{**NOTE, "number": 5, "comment": "요약"}, note],
        }
    )
    scope = selection_scope(group)
    assert "요약" not in scope and "예약" not in scope
    fields = [
        {"index": 42, "kind": "cell", "page": 3, "value": "예약 인원"},
        {"index": 46, "kind": "paragraph", "page": 3, "value": "주: 예약 많은 순. 표 1"},
    ]
    updates = [
        Update(index=42, before=fields[0]["value"], after="모의 실적"),
        Update(index=46, before=fields[1]["value"], after="주: 예약 적은 순. 표 1"),
    ]
    check_selection(scope, fields, updates, None)
    for visible in (fields, fields[:1]):
        with pytest.raises(HTTPException, match="INCOMPLETE_ANNOTATION"):
            check_selection(scope, visible, updates[:1], None)
    check_selection(scope, fields, updates[:1], None, reference_only=[2])
    for ignored in ([5], [1], [2, 2], [2, 5]):
        with pytest.raises(HTTPException, match="OUTSIDE_ANNOTATION"):
            check_selection(scope, fields, updates[:1], None, reference_only=ignored)
    legacy = json.dumps([{k: v for k, v in f.items() if k != "number"} for f in json.loads(scope)])
    check_selection(legacy, fields, updates[:1], None)
    with pytest.raises(HTTPException, match="OUTSIDE_ANNOTATION"):
        check_selection(legacy, fields, updates[:1], None, reference_only=[2])


def test_numbered_cell_notes_cannot_skip_the_other_requested_change():
    from fastapi import HTTPException

    from app.schemas.document_annotations import DocumentAnnotations
    from app.services.artifacts.annotation_scope import check_selection, selection_scope
    from app.services.artifacts.chat_revisions import Update

    group = DocumentAnnotations.model_validate(
        {
            "version_number": 2,
            "items": [
                {
                    "number": n,
                    "quote": "100",
                    "sheet": "예약",
                    "cells": address,
                    "start": 0,
                    "end": 3,
                }
                for n, address in enumerate(("B3:B6", "C6"), 1)
            ],
        }
    )
    fields = [
        {"index": i, "kind": "number", "address": v, "sheet": "예약"}
        for i, v in enumerate(("B4", "C6"))
    ]
    updates = [Update(index=i, before="100", after="105") for i in range(2)]
    scope = selection_scope(group)
    with pytest.raises(HTTPException, match="INCOMPLETE_ANNOTATION"):
        check_selection(scope, fields, updates[:1], None)
    check_selection(scope, fields, updates, None)
