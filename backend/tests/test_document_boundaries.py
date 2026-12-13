import uuid

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

from app.config import settings
from tests.authz.test_independent_job_authority import delegation as delegation
from tests.integration._seed import seed_conversation_with_agent


@pytest.mark.asyncio
async def test_images(tmp_path):
    from unittest.mock import AsyncMock

    from tests.test_attachment_inputs import (
        MAX_IMAGES_PER_CALL,
        AIMessage,
        AttachmentInputMiddleware,
        AttachmentInputs,
        ModelRequest,
        _file,
        _human,
        _png,
        _ref,
    )

    f = _file(tmp_path, "img.png", "image/png", _png())
    fs = {f.id: f}
    receipts = AsyncMock()
    mid = AttachmentInputMiddleware(
        AttachmentInputs(fs, True, load=AsyncMock(return_value=fs), receipt=receipts),
        context_window=64000,
    )
    msgs = [_human("example", [_ref(f, "image")]) for _ in range(MAX_IMAGES_PER_CALL + 2)]

    async def handler(req):
        count = sum(
            block.get("type") == "image"
            for m in req.messages
            for block in m.content
            if isinstance(block, dict)
        )
        assert count <= MAX_IMAGES_PER_CALL
        return AIMessage(content="ok")

    await mid.awrap_model_call(
        ModelRequest(
            model=FakeMessagesListChatModel(responses=[]), messages=[*msgs], system_message=None
        ),
        handler,
    )
    assert len(receipts.call_args.args[0]) == 1


@pytest.mark.asyncio
async def test_revoke(db, tmp_path, monkeypatch):
    import hashlib
    from unittest.mock import AsyncMock

    from app.services.chat import attachment_inputs as chat
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, TestSession
    from tests.test_attachment_inputs import (
        AIMessage,
        AttachmentInputMiddleware,
        AttachmentInputs,
        ModelRequest,
        _human,
    )
    from tests.test_chat_resource_context_support import seed_context_attachment

    monkeypatch.setattr(chat, "async_session", TestSession)
    a, b = (await seed_conversation_with_agent(), await seed_conversation_with_agent())
    f = await seed_context_attachment(db, a, tmp_path)
    f.content_sha256 = hashlib.sha256(b"enqueue snapshot").hexdigest()
    await db.commit()
    key = str(f.id)
    ref = {
        "id": key,
        "source_id": key,
        "source_conversation": str(a),
        "filename": f.filename,
        "document_kind": "file",
        "form": "text",
        "mime_type": "text/plain",
        "content_sha256": f.content_sha256,
    }
    msgs = [_human("use original", [ref]), AIMessage(content="done"), _human("unrelated", [])]
    load = chat._later_uploads(unit_context(TEST_USER_ID), b, {key: ref})
    for n in range(2):
        if n:
            await db.delete(f)
            await db.commit()
        mid = AttachmentInputMiddleware(
            AttachmentInputs({}, False, load=load, receipt=AsyncMock()), context_window=64000
        )
        handler = AsyncMock(return_value=AIMessage(content="ok"))
        try:
            await mid.awrap_model_call(
                ModelRequest(
                    model=FakeMessagesListChatModel(responses=[]),
                    messages=[*msgs],
                    system_message=None,
                ),
                handler,
            )
        except ResourceContextNotFoundError:
            pytest.fail("unrelated follow-up blocked")
        assert handler.await_count == 1


@pytest.mark.asyncio
async def test_parse_failure(tmp_path):
    from unittest.mock import AsyncMock

    from tests.test_attachment_inputs import (
        AIMessage,
        AttachmentInputMiddleware,
        AttachmentInputs,
        ModelRequest,
        _file,
        _human,
        _ref,
    )

    f = _file(
        tmp_path,
        "bad.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        b"corrupt",
    )
    good = _file(tmp_path, "ok.txt", "text/plain", b"readable")
    files = {f.id: f, good.id: good}
    mid = AttachmentInputMiddleware(
        AttachmentInputs(
            files,
            False,
            load=AsyncMock(return_value=files),
            receipt=AsyncMock(),
            parse=AsyncMock(side_effect=ValueError("invalid")),
        ),
        context_window=64000,
    )
    msgs = [_human("두 파일을 모두 읽고 비교해줘", [_ref(f, "document"), _ref(good, "text")])]

    async def handler(req):
        pytest.fail("model invoked despite missing required document")
        return AIMessage(content="ok")

    result = await mid.awrap_model_call(
        ModelRequest(
            model=FakeMessagesListChatModel(responses=[]), messages=[*msgs], system_message=None
        ),
        handler,
    )
    assert "보류" in result.result[0].content


@pytest.mark.asyncio
async def test_legacy(db, tmp_path):
    from app.services.chat_resource_context import (
        ChatResourceContextRequest,
        ChatResourceContextResolver,
        ChatResourceReference,
        ResourceContextDependencies,
        ResourceContextScope,
    )
    from tests.test_chat_resource_context_support import (
        seed_context_attachment,
        seed_resource_context,
        unit_context,
    )

    owner = await seed_resource_context(db)
    f = await seed_context_attachment(db, owner.conversation.id, tmp_path)
    scope = ResourceContextScope(
        context=unit_context(owner.user.id),
        agent_id=owner.agent.id,
        conversation_id=owner.conversation.id,
    )
    resolver = ChatResourceContextResolver(
        db, scope, ResourceContextDependencies(defer_documents=True)
    )
    frozen = await resolver.resolve(
        ChatResourceContextRequest(resources=[ChatResourceReference(kind="file", id=f.id)])
    )
    assert frozen.resources[0].text == ""


@pytest.mark.asyncio
async def test_steer(tmp_path):
    from unittest.mock import AsyncMock

    from app.schemas.conversation_graph_input import STEER_INPUT_MARKER
    from tests.test_attachment_inputs import (
        AIMessage,
        AttachmentInputMiddleware,
        AttachmentInputs,
        ModelRequest,
        _file,
        _human,
        _ref,
    )

    f = _file(tmp_path, "steer.txt", "text/plain", b"X" * 50000)
    files = {f.id: f}
    sizes = []
    for steering in [False, True]:
        receipt = AsyncMock()
        mid = AttachmentInputMiddleware(
            AttachmentInputs(files, False, load=AsyncMock(return_value=files), receipt=receipt),
            context_window=4096,
        )
        m = _human("read", [_ref(f, "text")])
        if steering:
            m.response_metadata[STEER_INPUT_MARKER] = True

        async def handler(req):
            assert "X" * 100 in req.messages[0].content[-1]["text"]
            sizes.append(len(req.messages[0].content[-1]["text"]))
            return AIMessage(content="ok")

        await mid.awrap_model_call(
            ModelRequest(
                model=FakeMessagesListChatModel(responses=[]), messages=[m], system_message=None
            ),
            handler,
        )
    assert sizes[1] <= sizes[0]


@pytest.mark.asyncio
async def test_delegation(db, delegation, client, tmp_path, monkeypatch):
    from app.services.chat.document_inputs import document_refs, resolve_documents
    from app.services.chat_resource_context import (
        ChatResourceContextRequest,
        ChatResourceContextResolver,
        ChatResourceReference,
        ResourceContextDependencies,
        ResourceContextScope,
    )
    from tests.test_independent_artifact_reads import _record_file, seed_artifact_conversation

    context, _, child_run, job = delegation
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "stored"))
    chat, agent = await seed_artifact_conversation()
    aid = await _record_file(
        tmp_path / "child",
        context=context,
        conversation_id=job.child_conversation_id,
        agent_id=job.child_agent_id,
        turn=str(child_run.id),
        name="result.md",
    )
    assert (await client.get(f"/api/artifacts/{aid}/download")).content == b"result.md"
    scope = ResourceContextScope(context, agent, chat)
    resolver = ChatResourceContextResolver(
        db, scope, ResourceContextDependencies(defer_documents=True)
    )
    frozen = await resolver.resolve(
        ChatResourceContextRequest(
            resources=[ChatResourceReference(kind="artifact", id=uuid.UUID(aid))]
        )
    )
    refs = document_refs(frozen, False)
    assert len(refs) == 1
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError

    try:
        files = await resolve_documents(db, context, refs)
    except ResourceContextNotFoundError:
        pytest.fail("delegated result was accepted but denied before inference")
    assert len(files) == 1
