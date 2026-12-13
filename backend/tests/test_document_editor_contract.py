import uuid

import pytest
from pydantic import ValidationError

from app.config import settings


@pytest.mark.asyncio
@pytest.mark.parametrize(("editor", "revisions"), [(False, True), (True, False), (True, True)])
async def test_editor_capabilities_are_opt_in_and_independent_of_read_formats(
    client, monkeypatch, editor, revisions
):
    monkeypatch.setattr(settings, "document_editor_enabled", editor)
    monkeypatch.setattr(settings, "artifact_revisions", revisions)
    monkeypatch.setattr(settings, "document_parse_formats", "")
    response = await client.get("/api/documents/capabilities")
    assert response.status_code == 200
    result = response.json()
    assert result["formats"] == {}
    assert result["revisions"] is revisions
    if editor and revisions:
        assert result["editor_protocol"] == 1
        assert isinstance(result["editors"], dict)
    else:
        assert {"editor_protocol", "editors"}.isdisjoint(result)


def test_direct_file_and_scoped_edit_are_distinct_contracts():
    from app.schemas.document_editing import DirectEdit, SelectionEdit

    target = str(uuid.uuid4())
    meta = {
        "session_id": str(uuid.uuid4()),
        "request_id": str(uuid.uuid4()),
        "target_conversation_id": str(uuid.uuid4()),
        "base_version_id": str(uuid.uuid4()),
        "base_sha256": "a" * 64,
        "file_sha256": "b" * 64,
        "operation": "direct_edit",
    }
    edit = {
        "alias": "doc1",
        "operations": [{"op": "replace_text", "target_id": target, "value": "바꾼 문장"}],
    }
    assert DirectEdit.model_validate(meta).model_dump(mode="json") == meta
    assert SelectionEdit.model_validate(edit).model_dump(mode="json") == edit
    for payload in [
        meta,
        {**edit, "file": "draft"},
        {**edit, "operations": []},
        {**edit, "operations": edit["operations"] * 2},
    ]:
        with pytest.raises(ValidationError):
            SelectionEdit.model_validate(payload)
    with pytest.raises(ValidationError):
        DirectEdit.model_validate({**meta, "base_sha256": "partial"})
