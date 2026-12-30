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


def test_saved_documents_are_private_and_local_edits_respect_stricter_policies(monkeypatch):
    from types import SimpleNamespace
    from typing import cast
    from uuid import uuid4

    from app.agent_runtime import saved_documents as chat
    from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY, resolve_runtime_policy
    from app.guardrails.tool_risk import ToolRiskPolicy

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
            runtime_policy=LEGACY_RUNTIME_POLICY,
            room_execution=None,
            legacy_document_approval=False,
            tool_risk=None,
        ),
    )
    monkeypatch.setattr(chat.settings, "artifact_revisions", True)
    monkeypatch.setattr(chat.settings, "document_editor_enabled", True)
    run = str(uuid4())
    layers, rules = chat.tools_for(cfg, run, False, None)
    assert {t.name for t in layers[0].tools} == {
        "inspect_saved_document",
        "revise_saved_document",
        "export_saved_pdf",
    }
    assert rules == {"export_saved_pdf": {"allowed_decisions": ["approve", "reject"]}}
    assert chat.tools_for(cfg, run, False, True)[1] is True
    for key in (chat.EDIT, f"builtin:{chat.EDIT}"):
        explicit = {key: {"allowed_decisions": ["approve", "reject"]}, "execute": True}
        policy = chat.tools_for(cfg, run, False, explicit)[1]
        assert isinstance(policy, dict)
        assert policy[chat.EDIT] == explicit[key] and policy["execute"] is True
    cfg.tool_risk = ToolRiskPolicy({"write_internal": "allow"}, frozenset({chat.EDIT}))
    policy = chat.tools_for(cfg, run, False, None)[1]
    assert isinstance(policy, dict) and policy[chat.EDIT] == chat.RULE
    cfg.tool_risk = ToolRiskPolicy({"write_internal": "block"})
    assert {t.name for t in chat.tools_for(cfg, run, False, None)[0][0].tools} == {
        "inspect_saved_document"
    }
    cfg.tool_risk = None
    cfg.runtime_policy = resolve_runtime_policy(
        {
            "version": 1,
            "filesystem": {"mode": "artifact_write"},
            "tool_approval": {"tools": {chat.EDIT: {"mode": "always"}}},
        }
    )
    policy = chat.tools_for(cfg, run, False, None)[1]
    assert isinstance(policy, dict) and policy[chat.EDIT] == chat.RULE
    cfg.runtime_policy = LEGACY_RUNTIME_POLICY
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


@pytest.mark.asyncio
async def test_pdf_uses_pinned_chat_version_and_rechecks_run_before_publishing(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from app.services.artifacts import chat_revisions as chat

    db, ctx, cid, run = MagicMock(), MagicMock(), uuid4(), uuid4()
    version, aid = uuid4(), uuid4()
    item = SimpleNamespace(id=aid, display_name="운행.hwpx", current_version_id=version)
    monkeypatch.setattr(chat, "active", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat, "find_one", AsyncMock(return_value=item))
    monkeypatch.setattr(
        chat.proposals, "version", AsyncMock(return_value=SimpleNamespace(sha256="a" * 64))
    )
    monkeypatch.setattr(chat.conversions, "targets", lambda ext: ["pdf"])
    requests = []

    async def convert(db, ctx, body, *, verify_run):
        assert await verify_run() == run
        requests.append(body)

    monkeypatch.setattr(chat.conversions, "convert", convert)
    args = db, ctx, cid, run, item.display_name
    with pytest.raises(ValueError, match="version changed"):
        await chat.export_pdf(*args, uuid4())
    assert not requests
    for _ in range(2):
        assert await chat.export_pdf(*args, version) == "운행.pdf"
    body, replay = requests
    assert body == replay
    assert body.target_conversation_id == cid
    assert body.source_id == aid and body.source_version_id == version
    assert body.source_sha256 == "a" * 64 and body.target_format == "pdf"

    async def canceled(*args, lock=False):
        if lock:
            raise ValueError("inactive")
        return []

    monkeypatch.setattr(chat, "active", canceled)
    with pytest.raises(ValueError, match="inactive"):
        await chat.export_pdf(*args, version)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_illustrated_report_can_be_inspected_before_requested_page_is_selected(monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi import HTTPException

    from app.models.conversation_artifact import ConversationArtifact
    from app.schemas.document_editing import MAX_EDIT_BYTES
    from app.services.artifacts import structured_edits as edits

    monkeypatch.setattr(edits.document_engine, "enabled", lambda kind: True)
    monkeypatch.setattr(edits.document_engine, "image", lambda kind: "image")
    report = ConversationArtifact(extension="hwpx", size_bytes=5365079)
    assert edits.engine(report) == "image"
    fields = [{"kind": "cell", "index": i} for i in range(627)]
    monkeypatch.setattr(edits, "get_fields", AsyncMock(return_value=fields))
    assert await edits.read(report, b"sample") == fields
    fields.extend([{}] * 2000)
    with pytest.raises(HTTPException, match="UNSUPPORTED_DOCUMENT"):
        await edits.read(report, b"sample")
    report.size_bytes = MAX_EDIT_BYTES + 1
    with pytest.raises(HTTPException, match="DOCUMENT_TOO_LARGE"):
        edits.engine(report)


def test_only_offer_unique_rendered_standalone_text_without_reindexing_cells():
    from defusedxml import ElementTree

    from app.services.artifacts.hangul_text import body_fields

    root = ElementTree.fromstring(
        "<s><p><run><t>주: 많은 순</t></run></p>"
        "<p><run><t>주: </t></run><run><t>적은 순</t></run></p>"
        "<p><run><t>다른 쪽</t></run></p><p><run><t>&lt;표 1&gt; 인원</t></run></p></s>"
    )
    text = {"paragraph": 0, "page": 3, "text": "주: 많은 순"}
    body = [
        text,
        {"paragraph": 1, "page": 3, "text": "주: 적은 순"},
        {"paragraph": 2, "page": 3, "text": "다른 내용"},
        {"paragraph": 3, "page": 3, "text": "<표 1> 인원"},
    ]
    [field] = body_fields(root, [{"body": body}], 629)
    assert (field["index"], field["role"], field["page"], field["value"]) == (
        629,
        "body",
        3,
        text["text"],
    )
    assert not body_fields(root, [{"body": [text, {**text, "page": 4}]}], 629)
    assert not body_fields(root, [{"body": [text]}], 2000)
    assert not body_fields(root, [{"paragraphs": [text]}], 629)


def test_caption_requires_rendered_text_match_in_single_run():
    from defusedxml import ElementTree

    from app.services.artifacts.hangul_text import caption_fields

    root = ElementTree.fromstring(
        '<s><p><run><t>&lt;표 2&gt; 인원<hp:nbSpace xmlns:hp="urn:h"/>많은 순</t></run></p></s>'
    )
    label = {"paragraph": 0, "page": 3, "text": "<표 2> 인원 많은 순"}
    geometry = [{"captions": [label]}]
    [target] = caption_fields(root, geometry, 627)
    assert target["limit"] == 120
    assert (target["index"], target["page"], target["value"]) == (627, 3, label["text"])
    label["text"] = "<표 2> 인원 적은 순"
    assert caption_fields(root, geometry, 627) == []


@pytest.mark.asyncio
async def test_chat_can_check_only_its_own_direct_revision_of_pinned_selection(monkeypatch):
    import json
    import uuid
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from app.services.artifacts import chat_revisions as chat

    run, other, cid, pinned, saved = (uuid.uuid4() for _ in range(5))
    db = MagicMock()
    item = SimpleNamespace(id=uuid.uuid4(), current_version_id=saved, display_name="계획.hwpx")
    db.scalars = AsyncMock(return_value=MagicMock())
    db.scalars.return_value.all.return_value = [item]
    ref = {"id": str(pinned), "source_id": str(item.id), "document_kind": "hwpx"}
    ctx = MagicMock()
    metadata = {"mode": "edit", "revision_run_id": str(run), "parent_version_id": str(pinned)}
    base = SimpleNamespace(id=saved, version_number=2, metadata_json=metadata)
    monkeypatch.setattr(chat, "active", AsyncMock(return_value=[ref]))
    monkeypatch.setattr(chat, "private_artifact_predicate", lambda ctx: True)
    monkeypatch.setattr(chat.proposals, "source", AsyncMock(return_value=item))
    monkeypatch.setattr(chat.proposals, "version", AsyncMock(return_value=base))

    async def inspect(caller):
        return json.loads(
            await chat.inspect(db, ctx, cid, caller, "hwpx", item.display_name, 3, True)
        )

    assert (await inspect(run))["version_id"] == str(saved)
    with pytest.raises(ValueError, match="Selected version"):
        await chat.find_one(db, ctx, cid, [ref], "hwpx", item.display_name)
    with pytest.raises(ValueError, match="Selected version"):
        await inspect(other)
    ref["edit_target_id"] = str(uuid.uuid4())
    with pytest.raises(ValueError, match="Selected version"):
        await inspect(run)
    del ref["edit_target_id"]
    for key, value in (
        ("mode", "restore"),
        ("parent_version_id", str(other)),
        ("revision_run_id", None),
    ):
        base.metadata_json = {**metadata, key: value}
        with pytest.raises(ValueError, match="Selected version"):
            await inspect(run)


@pytest.mark.asyncio
async def test_chat_resume_keeps_selected_document_scope_across_approvals(monkeypatch):
    import uuid
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from app.services.artifacts import chat_revisions as chat

    user, cid = uuid.uuid4(), uuid.uuid4()
    ctx = MagicMock(user_id=user)
    ref = {"id": str(uuid.uuid4()), "annotation_scope": [{"page": 3}]}

    def row(parent=None):
        return SimpleNamespace(
            id=uuid.uuid4(),
            user_id=user,
            run_source="CHAT",
            source="resume" if parent else "chat",
            parent_run_id=parent.id if parent else None,
            credential_subject_user_id=user,
            metadata_json={} if parent else {"attachment_inputs": {"items": [ref]}},
        )

    original = row()
    first = row(original)
    second = row(first)
    monkeypatch.setattr(chat, "private_run_predicate", lambda ctx: True)
    monkeypatch.setattr(chat, "require_private_actor", AsyncMock())
    monkeypatch.setattr(chat.proposals, "destination", AsyncMock())
    db = MagicMock(scalar=AsyncMock(side_effect=[second, first, original]))
    assert await chat.active(db, ctx, cid, second.id) == [ref]
    for invalid in (None, second, row()):
        if invalid is not None and invalid is not second:
            invalid.user_id = uuid.uuid4()
        db.scalar = AsyncMock(side_effect=[second, invalid])
        with pytest.raises(ValueError, match="active chat"):
            await chat.active(db, ctx, cid, second.id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        (422, "CONVERSION_LOSS", "일치"),
        (503, "DOCUMENT_ENGINE_INTERRUPTED", "변환 서비스"),
        (409, "SOURCE_CHANGED", "버전"),
        (404, "hidden other filename", "확인"),
    ],
)
async def test_pdf_error_identifies_recoverable_stage_without_leaking_details(
    status, detail, expected, monkeypatch
):
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from fastapi import HTTPException

    from app.authz.org_context import OrgContext
    from app.tools import saved_documents

    monkeypatch.setattr(saved_documents, "tenant_session", MagicMock())
    monkeypatch.setattr(
        saved_documents.chat_revisions,
        "export_pdf",
        AsyncMock(side_effect=HTTPException(status, detail)),
    )
    tools = saved_documents.revision_tools(OrgContext(uuid4(), uuid4(), uuid4()), uuid4(), uuid4())
    export = next(tool for tool in tools if tool.name == "export_saved_pdf")
    result = await export.ainvoke({"filename": "운행.xlsx", "version_id": str(uuid4())})
    assert result.startswith("PDF를 저장하지 못했습니다.")
    assert expected in result
    assert detail not in result
    if detail == "CONVERSION_LOSS":
        assert "추측하지" in result and "확인해 주세요" not in result


@pytest.mark.asyncio
async def test_title_growth_needs_a_render_check_before_saving(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from fastapi import HTTPException

    from app.models.conversation_artifact import ConversationArtifact
    from app.services.artifacts import structured_edits as edits

    fields: list[dict] = [
        {
            "index": 3,
            "value": "관측지 비교",
            "kind": "cell",
            "page": 3,
            "cell_index": 1,
            "cell_paragraph": 0,
        },
        {
            "index": 4,
            "value": "<표 2> 모의 예약 인원",
            "kind": "paragraph",
            "page": 3,
            "paragraph": 7,
            "role": "caption",
            "limit": 120,
        },
    ]
    monkeypatch.setattr(edits, "read", AsyncMock(return_value=fields))
    renderer = AsyncMock(return_value=b"reopened")
    verify = Mock()
    monkeypatch.setattr(edits.document_engine, "run", renderer)
    monkeypatch.setattr(edits.hangul, "check_edit", verify)
    body = edits.Request(
        base_version_id=uuid4(),
        base_sha256="a" * 64,
        request_id=uuid4(),
        changes=[
            edits.FieldEdit(index=3, before=fields[0]["value"], after="관측지별 예약 실적"),
            edits.FieldEdit(index=4, before=fields[1]["value"], after="<표 2> 예약·매출 현황"),
        ],
    )
    item = ConversationArtifact(extension="hwpx")
    assert await edits.apply(item, b"original", body) == b"reopened"
    args = renderer.await_args
    assert args is not None and args.args == ("checked_edit", "hwpx", "hwpx", b"original")
    changes = args.kwargs["changes"]
    assert [c["page"] for c in changes] == [3, 3]
    assert changes[0]["cell_index"] == 1 and changes[1]["role"] == "caption"
    verify.assert_called_once_with(b"original", b"reopened", changes)
    renderer.reset_mock()
    verify.reset_mock()
    renderer.side_effect = HTTPException(422, "DOCUMENT_ENGINE_FAILED")
    with pytest.raises(HTTPException):
        await edits.apply(item, b"original", body)
    renderer.assert_awaited_once()
    verify.assert_not_called()


@pytest.mark.asyncio
async def test_even_equal_length_body_edits_need_a_verified_page(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from app.models.conversation_artifact import ConversationArtifact
    from app.services.artifacts import structured_edits as edits

    field = {
        "index": 629,
        "value": "주: 많은 순",
        "kind": "paragraph",
        "page": 3,
        "paragraph": 21,
        "role": "body",
        "limit": 256,
    }
    monkeypatch.setattr(edits, "read", AsyncMock(return_value=[field]))
    renderer = AsyncMock(return_value=b"reopened")
    monkeypatch.setattr(edits.document_engine, "run", renderer)
    monkeypatch.setattr(edits.hangul, "check_edit", Mock())
    request = edits.Request(
        base_version_id=uuid4(),
        base_sha256="a" * 64,
        request_id=uuid4(),
        changes=[edits.FieldEdit(index=629, before="주: 많은 순", after="주: 적은 순")],
    )
    await edits.apply(ConversationArtifact(extension="hwpx"), b"original", request)
    args = renderer.await_args
    assert args is not None and args.args[0] == "checked_edit"
    [change] = args.kwargs["changes"]
    assert (change["role"], change["page"], change["paragraph"]) == ("body", 3, 21)


@pytest.mark.asyncio
async def test_pdf_confirmation_only_reports_pages_read_back_from_the_saved_version(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from fastapi import HTTPException

    from app.services.artifacts import chat_revisions as chat
    from app.services.artifacts import document_engine

    db, ctx, cid, run, version = MagicMock(), MagicMock(), uuid4(), uuid4(), uuid4()
    name = "겨울.hwpx"
    ref = SimpleNamespace(id=uuid4(), current_version_id=version, display_name=name)
    target = SimpleNamespace(id=uuid4(), extension="pdf", conversation_id=cid)
    saved = SimpleNamespace(id=uuid4(), sha256="d" * 64)
    receipt = {
        "artifact_id": str(target.id),
        "version_id": str(saved.id),
        "sha256": saved.sha256,
    }
    monkeypatch.setattr(chat, "active", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat, "find_one", AsyncMock(return_value=ref))
    monkeypatch.setattr(chat.proposals, "source", AsyncMock(return_value=target))
    monkeypatch.setattr(chat.proposals, "version", AsyncMock(return_value=saved))
    read = AsyncMock(return_value=b"%PDF-1.7")
    monkeypatch.setattr(chat.file_proposals, "read_verified_version", read)
    monkeypatch.setattr(chat.conversions, "targets", lambda fmt: ["pdf"])
    monkeypatch.setattr(chat.conversions, "convert", AsyncMock(return_value=(receipt, False)))
    audit = AsyncMock(return_value=b'[{"text":"first"},{"text":"second"}]')
    monkeypatch.setattr(document_engine, "run", audit)
    args = db, ctx, cid, run, name, version
    assert "2쪽" in await chat.export_pdf(*args, describe=True)
    read.assert_awaited_once_with(target, saved, receipt["sha256"])
    audit.assert_awaited_once_with("audit", "pdf", "pdf", b"%PDF-1.7")
    audit.side_effect = HTTPException(503, "private message")
    result = await chat.export_pdf(*args, describe=True)
    assert "저장" in result and "쪽 수를 확인하지 못" in result and "private" not in result
    target.conversation_id = uuid4()
    assert "쪽 수를 확인하지 못" in await chat.export_pdf(*args, describe=True)
    assert audit.await_count == 2


def test_styled_notes_require_the_original_line_and_keep_existing_field_indices():
    from defusedxml import ElementTree

    from app.services.artifacts.hangul_text import body_fields

    root = ElementTree.fromstring(
        '<s xmlns:h="urn:test"><p>'
        "<run><t>자료:<h:nbSpace/>표 1 </t></run>"
        '<run charPrIDRef="24"><t> 모의 예약 </t></run>'
        '<run charPrIDRef="12"><t>   주: 많은 순. 표 1  </t></run></p>'
        "<p><run><t>다음 단락</t></run></p></s>"
    )
    info = {"paragraph": 0, "page": 3, "text": "자료: 표 1  모의 예약    주: 많은 순. 표 1  "}
    single = {"paragraph": 1, "page": 3, "text": "다음 단락"}
    pages = [{"body": [info, single], "styled_body": True}]
    found = body_fields(root, pages, 601)
    assert found[0]["index"] == 601 and found[0]["value"] == "다음 단락"
    assert [(f["run_index"], f["value"]) for f in found[1:]] == [
        (1, "모의 예약"),
        (2, "주: 많은 순. 표 1"),
    ]
    assert found[-1]["limit"] == 256 - len(info["text"]) + len(found[-1]["value"])
    assert not body_fields(root, [{"body": [info]}], 620)
    for labels in ([{**info, "text": "다른 내용"}], [info, info], [{**info, "page": 0}]):
        assert not body_fields(root, [{"body": labels, "styled_body": True}], 615)
    assert body_fields(root, pages, 1999) == [{**found[0], "index": 1999}]
    root[0][0].append(ElementTree.fromstring("<pic/>"))
    assert not body_fields(root, [{"body": [info], "styled_body": True}], 620)


def test_styled_edit_replays_only_the_selected_run_and_checks_its_format(monkeypatch):
    from defusedxml import ElementTree

    from app.services.artifacts import hangul

    raw = (
        '<s><p><run><t>자료: 표 1</t></run><run charPrIDRef="8"><t>  주: 많은 순 </t></run></p></s>'
    )
    edited = raw.replace("많은", "적은")
    monkeypatch.setattr(
        hangul, "section", lambda data: (ElementTree.fromstring(data), {"other": b"identical"})
    )
    change = {
        "kind": "paragraph",
        "paragraph": 0,
        "role": "body",
        "run_index": 1,
        "before": "주: 많은 순",
        "after": "주: 적은 순",
    }
    hangul.check_edit(raw.encode(), edited.encode(), [change])
    for invalid in (
        edited.replace("표 1", "표 2"),
        edited.replace('IDRef="8', 'IDRef="7'),
        edited.replace("  주:", "주:"),
    ):
        with pytest.raises(ValueError, match="Out of scope change"):
            hangul.check_edit(raw.encode(), invalid.encode(), [change])
    with pytest.raises(ValueError, match="Run changed"):
        hangul.check_edit(raw.encode(), edited.encode(), [{**change, "before": "다른 내용"}])


def test_styled_replacements_keep_spaces_intact_and_reject_changes_across_controls():
    from defusedxml import ElementTree

    from app.services.artifacts.hangul_text import replace_run

    xml = (
        '<p xmlns:h="urn:hp"><run><t>출처</t></run><run charPrIDRef="7">'
        "<t>  주: 같은 순서.<h:nbSpace/>등급은 내부<h:fwSpace/>지표  </t></run></p>"
    )
    before = "주: 같은 순서. 등급은 내부 지표"
    edit = {"before": before, "run_index": 1}
    p = ElementTree.fromstring(xml)
    replace_run(p, {**edit, "after": before.replace("같은", "다른")})
    t = p[1][0]
    assert (t.text, t[0].tail, t[1].tail) == ("  주: 다른 순서.", "등급은 내부", "지표  ")
    assert [c.tag for c in t] == ["{urn:hp}nbSpace", "{urn:hp}fwSpace"]
    p = ElementTree.fromstring(xml)
    replace_run(p, {**edit, "after": before.replace("지표", "기준")})
    assert p[1][0][1].tail == "기준  "
    with pytest.raises(ValueError, match="control"):
        replace_run(ElementTree.fromstring(xml), {**edit, "after": "삭제"})


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_current_pdf_support_is_visible_when_checking_a_slide_title(monkeypatch, available):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from app.services.artifacts import chat_revisions as chat

    version = SimpleNamespace(id=uuid4(), version_number=3)
    file = SimpleNamespace(id=uuid4(), display_name="제안.pptx", current_version_id=version.id)
    fields = [{"kind": "slide", "slide": 3, "value": "일정"}]
    monkeypatch.setattr(chat, "active", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat, "find_one", AsyncMock(return_value=file))
    monkeypatch.setattr(chat.proposals, "version", AsyncMock(return_value=version))
    monkeypatch.setattr(
        chat.structured_edits, "targets", AsyncMock(return_value={"fields": fields})
    )
    monkeypatch.setattr(chat.conversions, "targets", lambda fmt: ["pdf"] if available else [])
    args = MagicMock(), MagicMock(), uuid4(), uuid4(), "pptx", "", 3
    full = json.loads(await chat.inspect(*args))
    assert full["pdf"] is available
    assert full.pop("fields") == fields
    assert full == json.loads(await chat.inspect(*args, metadata_only=True))
