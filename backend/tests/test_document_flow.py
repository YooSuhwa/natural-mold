"""Document flow regressions, starting with the 3ac071c25 baseline."""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.attachment_inputs import (
    AttachmentFile,
    AttachmentInputMiddleware,
    AttachmentInputs,
)
from app.exceptions import NotFoundError
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.schemas.chat_resource_context import (
    ChatResourceContextRequest,
    ChatResourceReference,
)
from app.services.artifact_service import ArtifactDeltaRecorder, ArtifactRuntimeContext
from app.services.artifact_storage import LocalArtifactStorageBackend
from app.services.artifacts.content import (
    get_artifact_download_path,
    read_artifact_text_content,
)
from app.services.chat.attachment_inputs import conversation_has_attachments
from app.services.chat_resource_context import ChatResourceContextResolver
from app.services.chat_resource_context_payload import (
    apply_frozen_resource_context,
    resource_context_user_message,
)
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_file_service import resolve_conversation_file
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.conftest import TestSession as SessionFactory
from tests.test_attachment_inputs import _call, _human, _pdf, _ref
from tests.test_chat_resource_context_support import (
    resource_context_resolver,
    seed_context_attachment,
    seed_resource_context,
    unit_context,
)


@pytest.mark.asyncio
async def test_conversation_move(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.config.settings.document_read_v2", True)
    seed = await seed_resource_context(db)
    rec = await seed_context_attachment(db, seed.conversation.id, tmp_path)
    p = Path(rec.storage_path)
    await asyncio.to_thread(p.write_bytes, _pdf("MOLDY-DOC-TRIAL-01", "", "MOLDY-DOC-TRIAL-03"))
    rec.filename = "sample.pdf"
    rec.mime_type = "application/pdf"
    rec.size_bytes = (await asyncio.to_thread(p.stat)).st_size
    target = Conversation(
        agent_id=seed.agent.id,
        title="B",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=seed.user.id,
        agent_name_snapshot=seed.agent.name,
        last_activity_at=datetime.now(UTC),
    )
    db.add(target)
    await db.flush()
    f = AttachmentFile(str(rec.id), rec.filename, rec.mime_type, p)
    mid = AttachmentInputMiddleware(AttachmentInputs({f.id: f}, True))
    q = [_human("question", [_ref(f, "pdf")])]
    digest = hashlib.sha256(await asyncio.to_thread(p.read_bytes)).hexdigest()
    txt = _call(mid, q)[0].content[1]["text"]
    ctx = unit_context(seed.user.id)
    frozen = await ChatResourceContextResolver(
        db,
        ResourceContextScope(context=ctx, agent_id=seed.agent.id, conversation_id=target.id),
    ).resolve(ChatResourceContextRequest(resources=[ChatResourceReference(kind="file", id=rec.id)]))
    msg = str(
        resource_context_user_message(
            apply_frozen_resource_context(
                {"messages": [{"role": "user", "content": "question"}]}, frozen
            )
        )
    )
    assert "MOLDY-DOC-TRIAL" in txt and "MOLDY-DOC-TRIAL" not in msg
    assert not frozen.resources[0].content_available
    assert not await conversation_has_attachments(db, conversation_id=target.id, context=ctx)
    assert "[1쪽] MOLDY-DOC-TRIAL-01\n[3쪽] MOLDY-DOC-TRIAL-03" in txt
    assert hashlib.sha256(await asyncio.to_thread(p.read_bytes)).hexdigest() == digest
    from app.services.chat.document_inputs import document_refs, resolve_documents
    from app.services.chat_resource_context import ResourceContextDependencies
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError

    deferred = await ChatResourceContextResolver(
        db,
        ResourceContextScope(context=ctx, agent_id=seed.agent.id, conversation_id=target.id),
        ResourceContextDependencies(defer_documents=True),
    ).resolve(ChatResourceContextRequest(resources=[ChatResourceReference(kind="file", id=rec.id)]))
    assert not deferred.resources[0].text
    refs = document_refs(deferred, True)
    authorized = await resolve_documents(db, ctx, refs)
    linked = AttachmentInputMiddleware(AttachmentInputs(authorized, True))
    assert _call(linked, [_human("question", refs)])[0].content[1]["text"] == txt
    await asyncio.to_thread(p.write_bytes, b"changed")
    with pytest.raises(ResourceContextNotFoundError):
        await resolve_documents(db, ctx, refs)
    await asyncio.to_thread(p.unlink)
    assert "MOLDY-DOC-TRIAL" not in _call(mid, q)[0].content[1]["text"]


@pytest.mark.asyncio
async def test_cross_run(tmp_path: Path) -> None:
    cid, aid = await seed_artifact_conversation()
    root = tmp_path / "work"
    await asyncio.to_thread(root.mkdir)
    store = LocalArtifactStorageBackend(tmp_path / "store")
    pairs = []
    for key in ["run1", "run2"]:
        r = ArtifactDeltaRecorder(
            session_factory=SessionFactory,
            context=ArtifactRuntimeContext(
                conversation_id=cid,
                org_context=unit_context(TEST_USER_ID),
                agent_id=aid,
                assistant_msg_id=key,
                output_dir=root,
            ),
            storage=store,
        )
        await r.prepare()
        await asyncio.to_thread((root / "memo.md").write_text, "memo " + key)
        result = await r.collect_after_tool_result(tool_name="write_file", tool_call_id=key)
        pairs.append((result[0]["id"], result[0]["op"]))
    assert pairs[0][0] != pairs[1][0] and [p[1] for p in pairs] == [
        "created",
        "created",
    ]


@pytest.mark.asyncio
async def test_storage_identical_version(tmp_path: Path) -> None:
    store = LocalArtifactStorageBackend(tmp_path / "store")
    params = {
        "conversation_id": uuid.uuid4(),
        "artifact_id": uuid.uuid4(),
        "version_number": 2,
        "display_name": "memo.md",
        "tenant_id": TEST_TENANT_ID,
    }
    p = tmp_path / "memo.md"
    await asyncio.to_thread(p.write_text, "A")
    a = await store.put_file(**params, source_path=p)
    await asyncio.to_thread(p.write_text, "B")
    with pytest.raises(FileExistsError):
        await store.put_file(**params, source_path=p)
    assert a.path
    assert (await asyncio.to_thread(a.path.read_text)) == "A"


@pytest.mark.asyncio
async def test_version_readback(db: AsyncSession, tmp_path: Path) -> None:
    seeded = await seed_resource_context(db)
    artifact = ConversationArtifact(
        user_id=seeded.user.id,
        agent_id=seeded.agent.id,
        conversation_id=seeded.conversation.id,
        assistant_msg_id=str(uuid.uuid4()),
        logical_path="report.txt",
        display_name="report.txt",
        mime_type="text/plain",
        artifact_kind="document",
        size_bytes=3,
        sha256="old-hash",
        status="ready",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(artifact)
    await db.flush()
    await asyncio.to_thread((tmp_path / "old.txt").write_text, "old", encoding="utf-8")
    await asyncio.to_thread((tmp_path / "new.txt").write_text, "new", encoding="utf-8")
    old = ArtifactVersion(
        artifact_id=artifact.id,
        version_number=1,
        object_key="old.txt",
        original_filename="report.txt",
        size_bytes=3,
        sha256=hashlib.sha256(b"old").hexdigest(),
    )
    new = ArtifactVersion(
        artifact_id=artifact.id,
        version_number=2,
        object_key="new.txt",
        original_filename="report.txt",
        size_bytes=3,
        sha256=hashlib.sha256(b"new").hexdigest(),
    )
    db.add_all([old, new])
    await db.flush()
    artifact.current_version_id = new.id
    await db.flush()

    frozen = await resource_context_resolver(db, seeded, tmp_path).resolve(
        ChatResourceContextRequest(
            resources=[ChatResourceReference(kind="artifact", id=artifact.id, version_id=old.id)]
        )
    )

    assert frozen.resources[0].version_id == old.id
    assert frozen.resources[0].text == "old"
    params = {
        "context": unit_context(seeded.user.id),
        "artifact_id": artifact.id,
        "storage": LocalArtifactStorageBackend(tmp_path),
    }
    preview = await read_artifact_text_content(db, **params)
    record, version, download = await get_artifact_download_path(db, **params)
    assert (
        version.id == new.id
        and preview.text == (await asyncio.to_thread(download.read_text)) == "new"
    )


@pytest.mark.asyncio
async def test_work_files_in_output_snapshot(tmp_path: Path) -> None:
    cid, aid = await seed_artifact_conversation()
    root = tmp_path / str(cid)
    await asyncio.to_thread(root.mkdir)
    r = ArtifactDeltaRecorder(
        session_factory=SessionFactory,
        context=ArtifactRuntimeContext(
            conversation_id=cid,
            org_context=unit_context(TEST_USER_ID),
            agent_id=aid,
            assistant_msg_id="snapshot-probe",
            output_dir=root,
        ),
        storage=LocalArtifactStorageBackend(tmp_path / "storage"),
    )
    await r.prepare()
    work = root / ".moldy-work"
    await asyncio.to_thread(work.mkdir)
    await asyncio.to_thread((work / "input.json").write_text, "{}")
    await asyncio.to_thread((work / "preview.png").write_bytes, b"test")
    assert not await r.collect_after_tool_result(tool_name="write_file", tool_call_id="scratch")
    variants: tuple[Literal["original"], Literal["preview"]] = ("original", "preview")
    for variant in variants:
        with pytest.raises(NotFoundError) as denied:
            await resolve_conversation_file(tmp_path, cid, ".moldy-work/input.json", variant)
        assert denied.value.status == 404
    await asyncio.to_thread((root / "input.json").write_text, "{}")
    await asyncio.to_thread((root / "result.md").write_text, "sample")
    rows = await r.collect_after_tool_result(
        tool_name="execute_in_skill", tool_call_id="mock-skill"
    )
    paths = sorted(str(row["path"]) for row in rows)
    assert paths == ["input.json", "result.md"]


@pytest.mark.asyncio
async def test_version_routes(client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "store"))
    cid, aid = await seed_artifact_conversation()
    recorder = ArtifactDeltaRecorder(
        session_factory=SessionFactory,
        context=ArtifactRuntimeContext(
            conversation_id=cid,
            org_context=unit_context(TEST_USER_ID),
            agent_id=aid,
            assistant_msg_id="document-version",
            output_dir=tmp_path,
        ),
    )
    await recorder.prepare()
    for text in ["first", "second"]:
        await asyncio.to_thread((tmp_path / "item.md").write_text, text)
        events = await recorder.collect_after_tool_result(tool_name="write_file", tool_call_id=text)
        if text == "first":
            first = events[0]
    await asyncio.to_thread((tmp_path / "other.md").write_text, "unrelated")
    foreign = (
        await recorder.collect_after_tool_result(tool_name="write_file", tool_call_id="foreign")
    )[0]
    assert foreign["id"] != first["id"]
    aid = first["id"]
    versions = await client.get(f"/api/artifacts/{aid}/versions?limit=1")
    assert versions.json()["items"][0]["version_number"] == 2
    assert versions.json()["next_cursor"] == "2"
    for prefix in ["/api", f"/api/conversations/{cid}"]:
        for action in ["content", "download"]:
            url = f"{prefix}/artifacts/{aid}/{action}"
            for pin, expected in [(f"?version_id={first['version_id']}", "first"), ("", "second")]:
                response = await client.get(url + pin)
                assert response.status_code == 200
                assert (
                    response.json()["text"] if action == "content" else response.text
                ) == expected
            for wrong in (uuid.uuid4(), foreign["version_id"]):
                assert (await client.get(url + f"?version_id={wrong}")).status_code == 404


@pytest.mark.asyncio
async def test_failed_document_reselection_requires_original_digest(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.conversation_run import ConversationRun
    from app.services.chat.document_inputs import previous_documents
    from app.services.documents import run_documents
    from tests.integration._seed import seed_conversation_with_agent
    from tests.test_attachment_inputs import _seed_run

    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    context = unit_context(TEST_USER_ID)
    rec = await seed_context_attachment(db, cid, tmp_path)
    key = str(rec.id)
    run = await db.get(ConversationRun, rid)
    assert run
    digest = hashlib.sha256(await asyncio.to_thread(Path(rec.storage_path).read_bytes)).hexdigest()
    ref = {
        "id": key,
        "filename": rec.filename,
        "form": "document",
        "mime_type": rec.mime_type,
        "content_sha256": digest,
    }
    job = {"status": "failed", "ref_key": key, "retryable": True}
    run.metadata_json = {"attachment_inputs": {"items": [ref]}, "document_jobs": {key: job}}
    await db.flush()
    status = (await run_documents(db, context, cid, rid))["items"][0]
    assert status["retry_reference"] == {"kind": "file", "id": key, "label": rec.filename}
    monkeypatch.setattr("app.config.settings.document_read_v2", False)
    rec.mime_type = "application/pdf"
    run.metadata_json = {
        **(run.metadata_json or {}),
        "attachment_inputs": {"items": [{**ref, "form": "pdf", "mime_type": "application/pdf"}]},
    }
    await db.flush()
    stopped = (await run_documents(db, context, cid, rid))["items"][0]
    assert not stopped["retryable"] and "retry_reference" not in stopped
    failed: set[str] = set()
    await previous_documents(db, context, cid, failed=failed)
    assert failed == {key}
    await asyncio.to_thread(Path(rec.storage_path).write_text, "different")
    status = (await run_documents(db, context, cid, rid))["items"][0]
    assert not status["retryable"] and "retry_reference" not in status
    assert "ref_key" not in status and "job_id" not in status
    await db.delete(rec)
    await db.flush()
    status = (await run_documents(db, context, cid, rid))["items"][0]
    assert not status["retryable"] and "retry_reference" not in status
    assert "ref_key" not in status and "job_id" not in status


@pytest.mark.asyncio
async def test_selection_is_bound_to_run_revision_and_source(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.conversation_run import ConversationRun
    from app.services.chat.document_inputs import previous_documents
    from app.services.documents import run_documents
    from tests.integration._seed import seed_conversation_with_agent
    from tests.test_attachment_inputs import _seed_run

    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    context = unit_context(TEST_USER_ID)
    rec = await seed_context_attachment(db, cid, tmp_path)
    key = str(rec.id)
    run = await db.get(ConversationRun, rid)
    assert run
    digest = hashlib.sha256(await asyncio.to_thread(Path(rec.storage_path).read_bytes)).hexdigest()
    ref = {
        "id": key,
        "filename": rec.filename,
        "form": "document",
        "mime_type": rec.mime_type,
        "content_sha256": digest,
    }
    from app.services import document_jobs
    from app.services.chat.document_inputs import document_refs
    from app.services.chat_resource_context import (
        ResourceContextDependencies,
        ResourceContextNotFoundError,
    )
    from tests.conftest import TestSession

    run.metadata_json = {"attachment_inputs": {"items": [ref]}}
    await db.commit()
    monkeypatch.setattr(document_jobs, "tenant_sessions", lambda _: TestSession)
    monkeypatch.setattr(document_jobs.settings, "document_read_v2", True)
    jobs = document_jobs.DocumentJobs(context, cid, rid)
    await jobs.hold([key], {key: "a" * 64})
    await db.refresh(run)
    item = (await run_documents(db, context, cid, rid))["items"][0]["retry_reference"]
    assert item["document_selection"]["run_id"] == str(rid)
    failed: set[str] = set()
    await previous_documents(db, context, cid, failed=failed)
    assert key in failed
    resolver = ChatResourceContextResolver(
        db,
        ResourceContextScope(context=context, agent_id=uuid.uuid4(), conversation_id=cid),
        ResourceContextDependencies(defer_documents=True),
    )
    request = ChatResourceContextRequest.model_validate({"resources": [item]})
    snapshot = await resolver.resolve(request)
    assert document_refs(snapshot, False)[0]["approved_block"] == "a" * 64
    assert snapshot.resources[0].to_public_reference() == item
    from app.services.steer_inputs import same_references

    assert not same_references(
        snapshot.model_dump(mode="json"),
        ChatResourceContextRequest.model_validate({"resources": [{"kind": "file", "id": key}]}),
    )
    from app.config import settings

    monkeypatch.setattr(settings, "document_read_v2", False)
    with pytest.raises(ResourceContextNotFoundError):
        await resolver.resolve(request)
    await resolver.reauthorize(snapshot)
    monkeypatch.setattr(settings, "document_read_v2", True)
    for field, value in [("blocks", ["b" * 64]), ("run_id", str(uuid.uuid4())), ("revision", 77)]:
        changed = {**item, "document_selection": {**item["document_selection"], field: value}}
        with pytest.raises(ResourceContextNotFoundError):
            await resolver.resolve(
                ChatResourceContextRequest.model_validate({"resources": [changed]})
            )
    await jobs.hold([key], {key: "b" * 64})
    await db.refresh(run)
    with pytest.raises(ResourceContextNotFoundError):
        await resolver.reauthorize(snapshot)


@pytest.mark.asyncio
async def test_search_attachment_by_conversation(client, db: AsyncSession, tmp_path: Path):
    from app.services.documents import list_attachments
    from tests.integration._seed import seed_conversation_with_agent

    cid = await seed_conversation_with_agent()
    row = await db.get(Conversation, cid)
    assert row
    row.title = "출장보고서_5%"
    rec = await seed_context_attachment(db, cid, tmp_path)
    await db.flush()
    result = await list_attachments(db, unit_context(TEST_USER_ID), "출장보고서_5%", None, 10)
    assert [item["id"] for item in result["items"]] == [rec.id]
    await db.commit()
    listing = await client.get("/api/documents/attachments", params={"q": row.title})
    assert listing.status_code == 200
    assert listing.headers.get_list("cache-control") == ["private, no-store"]
    assert [item["id"] for item in listing.json()["items"]] == [str(rec.id)]


@pytest.mark.asyncio
async def test_old_approval_checks_the_original_attachment(db: AsyncSession, tmp_path: Path):
    from app.models.conversation_run import ConversationRun
    from app.services.chat.document_inputs import interrupted_documents_available
    from tests.integration._seed import seed_conversation_with_agent
    from tests.test_attachment_inputs import _seed_run

    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    rec = await seed_context_attachment(db, cid, tmp_path)
    run = await db.get(ConversationRun, rid)
    assert run
    context = unit_context(TEST_USER_ID)
    run.metadata_json = {
        "attachment_inputs": {
            "items": [
                {
                    "id": str(rec.id),
                    "form": "text",
                    "filename": rec.filename,
                    "mime_type": rec.mime_type,
                }
            ]
        }
    }
    await db.flush()
    assert not await interrupted_documents_available(db, context, run)
    path = Path(rec.storage_path)
    rec.content_sha256 = hashlib.sha256(await asyncio.to_thread(path.read_bytes)).hexdigest()
    await db.flush()
    assert await interrupted_documents_available(db, context, run)
    await asyncio.to_thread(path.write_bytes, b"x" * rec.size_bytes)
    assert not await interrupted_documents_available(db, context, run)
    await db.delete(rec)
    await db.flush()
    assert not await interrupted_documents_available(db, context, run)


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["L2–2", "L2–L2"])
async def test_range_link_reads_only_the_pinned_excerpt(
    client, db: AsyncSession, tmp_path: Path, selection: str
):
    from app.models.conversation_run import ConversationRun
    from app.services.documents import message_evidence
    from tests.integration._seed import seed_conversation_with_agent
    from tests.test_attachment_inputs import _seed_run

    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    rec = await seed_context_attachment(db, cid, tmp_path)
    path = Path(rec.storage_path)
    data = b"unrelated\nRIGHT HERE\nother"
    await asyncio.to_thread(path.write_bytes, data)
    run = await db.get(ConversationRun, rid)
    assert run
    context = unit_context(TEST_USER_ID)
    ref = {
        "id": str(rec.id),
        "form": "text",
        "filename": rec.filename,
        "mime_type": rec.mime_type,
        "content_sha256": hashlib.sha256(data).hexdigest(),
    }
    item = {
        "ref": ref,
        "partial": False,
        "selection": selection,
        "alias": "doc2",
        "page": None,
        "cited": True,
        "range_sha256": hashlib.sha256(b"RIGHT HERE").hexdigest(),
    }
    run.metadata_json = {"document_evidence": [item]}
    await db.flush()
    source = (await message_evidence(db, context, cid, rid))["items"][0]
    assert source["marker"] == f"[doc2:{selection}]"
    from app.services.chat.document_inputs import read_evidence_excerpt

    with pytest.raises(NotFoundError):
        await read_evidence_excerpt(
            db,
            context,
            run,
            [{**item, "ref": {**ref, "content_sha256": None}}],
            uuid.UUID(source["citation_id"]),
        )
    with pytest.raises(NotFoundError):
        await read_evidence_excerpt(
            db,
            context,
            run,
            [{**item, "ref": {**ref, "form": "document"}}],
            uuid.UUID(source["citation_id"]),
        )
    assert source["url"].endswith("/evidence?citation_id=" + source["citation_id"])
    assert "RIGHT HERE" not in str(source)
    await db.commit()
    documents = await client.get(f"/api/conversations/{cid}/runs/{rid}/documents")
    excerpt = await client.get(source["url"])
    for response in (documents, excerpt):
        assert response.status_code == 200, response.text
        assert response.headers.get_list("cache-control") == ["private, no-store"]
    assert excerpt.text == "RIGHT HERE"
    assert (await message_evidence(db, context, cid, rid, uuid.UUID(source["citation_id"])))[
        "excerpt"
    ] == "RIGHT HERE"
    await db.delete(rec)
    await db.flush()
    gone = (await message_evidence(db, context, cid, rid))["items"][0]
    assert "marker" not in gone and "url" not in gone and "label" not in gone
    with pytest.raises(NotFoundError):
        await message_evidence(db, context, cid, rid, uuid.UUID(source["citation_id"]))


@pytest.mark.asyncio
async def test_stop_new_binary_reads_but_resume_accepted_ones(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from app.config import settings
    from app.services.chat_resource_context import ResourceContextDependencies
    from tests.integration._seed import seed_conversation_with_agent

    cid = await seed_conversation_with_agent()
    rec = await seed_context_attachment(db, cid, tmp_path)
    rec.mime_type = "application/pdf"
    await db.flush()
    scope = ResourceContextScope(
        context=unit_context(TEST_USER_ID), agent_id=uuid.uuid4(), conversation_id=cid
    )
    resolver = ChatResourceContextResolver(
        db, scope, ResourceContextDependencies(defer_documents=True)
    )
    req = ChatResourceContextRequest(resources=[ChatResourceReference(kind="file", id=rec.id)])
    monkeypatch.setattr(settings, "document_read_v2", True)
    old = await resolver.resolve(req)
    assert old.resources[0].document
    monkeypatch.setattr(settings, "document_read_v2", False)
    assert (await resolver.reauthorize(old)).resources[0].document
    fresh = await resolver.resolve(req)
    assert not fresh.resources[0].document and not fresh.resources[0].content_available


async def test_resumed_job_shows_its_verified_document_without_granting_retry(
    db: AsyncSession, tmp_path: Path
) -> None:
    from app.models.conversation_run import ConversationRun
    from app.services.documents import run_documents
    from tests.integration._seed import seed_conversation_with_agent
    from tests.test_attachment_inputs import _seed_run

    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    context = unit_context(TEST_USER_ID)
    rec = await seed_context_attachment(db, cid, tmp_path)
    key = str(rec.id)
    run = await db.get(ConversationRun, rid)
    assert run
    path = Path(rec.storage_path)
    ref = {
        "id": key,
        "filename": rec.filename,
        "form": "document",
        "mime_type": rec.mime_type,
        "content_sha256": hashlib.sha256(await asyncio.to_thread(path.read_bytes)).hexdigest(),
        "source_id": key,
        "source_conversation": str(cid),
        "document_kind": "file",
    }
    job = {"status": "ready", "ref_key": key, "retryable": False}
    run.source = "resume"
    run.status = "running"
    run.is_active = True
    run.metadata_json = {"document_jobs": {key: job}}
    await db.flush()
    assert (await run_documents(db, context, cid, rid))["items"] == [
        {"status": "parsing", "retryable": False}
    ]
    run.metadata_json = {"document_evidence": [{"ref": ref}], "document_jobs": {key: job}}
    await db.flush()
    status = (await run_documents(db, context, cid, rid))["items"][0]
    assert status == {**job, "filename": rec.filename}
    hidden = {"status": "unavailable", "retryable": False}
    run.status = "completed"
    run.is_active = False
    run.metadata_json = {"document_jobs": {key: job}}
    await db.flush()
    assert (await run_documents(db, context, cid, rid))["items"] == [hidden]
    for evidence in [
        [],
        [{"ref": ref, "omitted_reason": "budget"}],
        [{"ref": {**ref, "id": str(uuid.uuid4())}}],
    ]:
        run.metadata_json = {"document_jobs": {key: job}, "document_evidence": evidence}
        await db.flush()
        assert (await run_documents(db, context, cid, rid))["items"] == [hidden]
    run.metadata_json = {"document_evidence": [{"ref": ref}], "document_jobs": {key: job}}
    await db.flush()
    await asyncio.to_thread(path.write_bytes, b"changed")
    assert (await run_documents(db, context, cid, rid))["items"] == [hidden]


@pytest.mark.asyncio
async def test_history_budget_does_not_report_duplicate_artifacts_as_unavailable(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.conversation_run import ConversationRun
    from app.services.chat import document_inputs
    from app.services.documents import run_documents
    from tests.integration._seed import seed_conversation_with_agent
    from tests.test_attachment_inputs import _seed_run

    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    run = await db.get(ConversationRun, rid)
    assert run
    old, current, unrelated = [str(uuid.uuid4()) for _ in range(3)]
    ref = {"document_kind": "artifact", "source_id": str(uuid.uuid4())}
    run.metadata_json = {
        "document_evidence": [
            {"ref": {**ref, "id": old}, "omitted_reason": "budget"},
            {"ref": {**ref, "id": current}},
            {"ref": {**ref, "id": unrelated, "source_id": unrelated}, "omitted_reason": "budget"},
        ],
        "document_jobs": {key: {"status": "ready"} for key in (old, current, unrelated)},
    }
    await db.flush()
    visible = True

    async def verified_name(*args: object) -> str | None:
        return "report.xlsx" if visible and args[-1] == current else None

    monkeypatch.setattr(document_inputs, "delivered_document_name", verified_name)
    hidden = {"status": "unavailable", "retryable": False}
    ctx = unit_context(TEST_USER_ID)
    assert (await run_documents(db, ctx, cid, rid))["items"] == [
        {"filename": "report.xlsx", "status": "ready", "retryable": False},
        hidden,
    ]
    visible = False
    assert (await run_documents(db, ctx, cid, rid))["items"] == [hidden] * 3
