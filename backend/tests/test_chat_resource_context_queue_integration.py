from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.authz.conversation_scope import require_conversation_agent_id
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.services import conversation_run_queue_worker, conversation_run_service
from app.services.chat_resource_context_payload import (
    INTERNAL_RESOURCE_CONTEXT_KEY,
    frozen_resource_context_from_payload,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import (
    context_command,
    input_for_command,
    seed_context_attachment,
)

pytestmark = pytest.mark.usefixtures("detached_reader")


async def _active_run(db: AsyncSession, conversation_id: uuid.UUID) -> ConversationRun:
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    active = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=unit_context(TEST_USER_ID),
        source="chat",
        input_preview="active",
    )
    await conversation_run_service.transition_run(
        db, active, "running", worker_instance_id="remote-worker"
    )
    return active


@pytest.mark.asyncio
async def test_interrupt_retry_does_not_repeat_cancel_or_refresh_context(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    await _active_run(db, conversation_id)
    attachment = await seed_context_attachment(db, conversation_id, tmp_path)
    await db.commit()
    endpoint = f"/api/conversations/{conversation_id}/ag-ui/runs"
    body = context_command(
        conversation_id, attachment.id, "interrupt-context-retry", strategy="interrupt"
    )

    first = await client.post(endpoint, json=body)
    accepted_input = (await input_for_command(db, conversation_id, body["runId"])).id
    await run_in_threadpool(
        Path(attachment.storage_path).write_text,
        "changed before retry",
        encoding="utf-8",
    )
    second = await client.post(endpoint, json=body)

    assert first.status_code == 200
    assert second.status_code == 200
    queued = await input_for_command(db, conversation_id, body["runId"])
    assert queued.id == accepted_input
    frozen = frozen_resource_context_from_payload(queued.input_payload)
    assert frozen is not None
    assert frozen.resources[0].document and not frozen.resources[0].text
    assert frozen.resources[0].content_sha256 == hashlib.sha256(b"enqueue snapshot").hexdigest()
    steer_audits = (
        await db.scalars(
            select(AuditEvent).where(AuditEvent.action == "conversation.run_steer_request")
        )
    ).all()
    assert len(steer_audits) == 1


@pytest.mark.asyncio
async def test_dispatch_fails_honestly_when_context_access_is_revoked(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    active = await _active_run(db, conversation_id)
    attachment = await seed_context_attachment(db, conversation_id, tmp_path)
    await db.commit()
    endpoint = f"/api/conversations/{conversation_id}/ag-ui/runs"

    accepted = await client.post(
        endpoint, json=context_command(conversation_id, attachment.id, "revoked-context")
    )
    assert accepted.status_code == 200
    await db.delete(attachment)
    await conversation_run_service.transition_run(db, active, "completed")
    await db.commit()

    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)

    queued = await input_for_command(db, conversation_id, "revoked-context")
    await db.refresh(queued)
    assert queued.status == "failed"
    assert queued.run_id is not None
    failed_run = await conversation_run_service.get_run_for_user(
        db,
        conversation_id=conversation_id,
        run_id=queued.run_id,
        context=unit_context(TEST_USER_ID),
    )
    assert failed_run is not None
    assert failed_run.error_code == "queue_resource_context_unavailable"


@pytest.mark.asyncio
async def test_queue_edit_refreezes_refs_and_never_accepts_internal_snapshot(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    await _active_run(db, conversation_id)
    attachment = await seed_context_attachment(db, conversation_id, tmp_path)
    await db.commit()
    command_endpoint = f"/api/conversations/{conversation_id}/ag-ui/runs"
    accepted = await client.post(
        command_endpoint,
        json=context_command(conversation_id, attachment.id, "editable-context"),
    )
    assert accepted.status_code == 200, accepted.text
    input_id = (await input_for_command(db, conversation_id, "editable-context")).id
    await run_in_threadpool(
        Path(attachment.storage_path).write_text,
        "edited snapshot",
        encoding="utf-8",
    )
    edit_endpoint = f"/api/conversations/{conversation_id}/run-inputs/{input_id}"

    edited = await client.patch(
        edit_endpoint,
        json={
            "expected_revision": 1,
            "input": {
                "messages": [{"role": "user", "content": "edited question"}],
                "resource_context": [{"kind": "file", "id": str(attachment.id)}],
            },
        },
    )
    forged = await client.patch(
        edit_endpoint,
        json={
            "expected_revision": 2,
            "input": {INTERNAL_RESOURCE_CONTEXT_KEY: {"resources": []}},
        },
    )

    assert edited.status_code == 200
    assert edited.json()["resource_context"] == [{"kind": "file", "id": str(attachment.id)}]
    assert INTERNAL_RESOURCE_CONTEXT_KEY not in edited.json()["input_payload"]
    assert forged.status_code == 422
    queued = await db.get(ConversationRunInput, input_id)
    assert queued is not None
    frozen = frozen_resource_context_from_payload(queued.input_payload)
    assert frozen is not None
    assert frozen.resources[0].document and not frozen.resources[0].text
    assert frozen.resources[0].content_sha256 == hashlib.sha256(b"edited snapshot").hexdigest()
    assert queued.revision == 2


@pytest.mark.asyncio
async def test_refused_queue_retry_matches_refs_after_snapshot_is_discarded(
    client: AsyncClient, db: AsyncSession, tmp_path: Path
) -> None:
    from app.services.conversation_run_queue_payload import refused_payload

    conversation_id = await seed_conversation_with_agent()
    await _active_run(db, conversation_id)
    attachment = await seed_context_attachment(db, conversation_id, tmp_path)
    await db.commit()
    endpoint = f"/api/conversations/{conversation_id}/ag-ui/runs"
    body = context_command(conversation_id, attachment.id, "refused-context-retry")
    first = await client.post(endpoint, json=body)
    assert first.status_code == 200
    queued = await input_for_command(db, conversation_id, body["runId"])
    input_id = queued.id
    queued.input_payload = refused_payload(queued.id, queued.input_payload)
    await db.commit()

    retry = await client.post(endpoint, json=body)
    assert retry.status_code == 200
    assert (await input_for_command(db, conversation_id, body["runId"])).id == input_id
    body["forwardedProps"]["moldy"]["resourceContext"]["resources"][0]["id"] = str(uuid.uuid4())
    conflict = await client.post(endpoint, json=body)
    assert conflict.status_code == 409


@pytest.mark.asyncio
async def test_queued_document_retry_edit_resume_and_revoke(client, db, tmp_path, monkeypatch):
    from dataclasses import replace

    from app.config import settings
    from app.exceptions import AppError
    from app.services.chat.attachment_inputs import prepare_attachment_inputs
    from app.services.chat.document_inputs import document_refs, evidence_for_run, resolve_documents
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from app.services.chat_resource_context_integration import reauthorize_resource_context_payload
    from app.services.chat_resource_context_sources import ResourceContextScope
    from tests.test_artifacts_router import _create_artifact

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "store"))
    src, aid = await _create_artifact(tmp_path)
    url = f"/api/artifacts/{aid}"
    v1 = (await client.get(url + "/versions")).json()["items"][0]["version_id"]
    cid = await seed_conversation_with_agent()
    active = await _active_run(db, cid)
    await db.commit()
    command = context_command(cid, uuid.uuid4(), "version-queue")
    ref = {"kind": "artifact", "id": aid, "version_id": v1}
    command["forwardedProps"]["moldy"]["resourceContext"]["resources"] = [ref]
    endpoint = f"/api/conversations/{cid}/ag-ui/runs"
    accepted = await client.post(endpoint, json=command)
    assert accepted.status_code == 200, accepted.text
    queued = await input_for_command(db, cid, "version-queue")
    first = queued.input_payload
    proposal = (
        await client.post(
            url + "/proposals",
            json={
                "base_version_id": v1,
                "target_conversation_id": src,
                "mode": "edit",
                "request_id": str(uuid.uuid4()),
                "changes": [{"op": "replace", "before": "hello", "value": "ONLY-V2"}],
            },
        )
    ).json()
    confirmed = await client.post(
        url + "/proposals/" + proposal["proposal_id"] + "/commit",
        json={key: proposal[key] for key in ("base_version_id", "digest", "request_id")},
    )
    assert confirmed.status_code == 201
    v2 = confirmed.json()["version_id"]
    assert (await client.post(endpoint, json=command)).status_code == 200
    await db.refresh(queued)
    assert queued.input_payload == first and queued.revision == 1
    context = unit_context(TEST_USER_ID)
    assert active.agent_id is not None
    scope = ResourceContextScope(context, active.agent_id, cid)
    payload = await reauthorize_resource_context_payload(db, scope, first)

    async def prepare(data, tag):
        return await prepare_attachment_inputs(
            db,
            run_id=active.id,
            conversation_id=cid,
            context=context,
            model_id=None,
            attachment_ids=None,
            input_payload=data,
            tag_input=tag,
        )

    _, initial = await prepare(payload, True)
    assert initial and v1 in initial.files
    decision = {"decisions": [{"type": "approve"}]}
    unchanged, resumed = await prepare(decision, False)
    assert unchanged == decision and resumed and resumed.load
    assert (await resumed.load([v1]))[v1].path.read_bytes().endswith(b"hello")
    edit = f"/api/conversations/{cid}/run-inputs/{queued.id}"
    body = {
        "expected_revision": 1,
        "input": {
            "messages": [{"role": "user", "content": "change version"}],
            "resource_context": [{**ref, "version_id": v2}],
        },
    }
    edited = await client.patch(edit, json=body)
    assert edited.status_code == 200, edited.text
    assert (
        await client.patch(
            edit, json={**body, "input": {**body["input"], "resource_context": [ref]}}
        )
    ).status_code == 409
    await db.refresh(queued)
    updated = frozen_resource_context_from_payload(queued.input_payload)
    assert updated and document_refs(updated, False)[0]["id"] == v2
    assert list(await resumed.load([v1, v2])) == [v1]
    frozen = frozen_resource_context_from_payload(first)
    assert frozen
    refs = document_refs(frozen, False)
    assert "hello" not in str(first)
    with pytest.raises(AppError):
        await resolve_documents(db, replace(context, org_id=uuid.uuid4()), refs)
    active.metadata_json = {
        **(active.metadata_json or {}),
        "document_evidence": [{"ref": refs[0], "page": None, "partial": False, "alias": "doc1"}],
    }
    await db.commit()
    [item] = await evidence_for_run(db, context, active)
    assert v1 in str(item)
    assert item["version_number"] == 1 and "marker" not in item
    metadata = active.metadata_json
    assert metadata is not None
    record = metadata["document_evidence"][0]
    [quoted] = await evidence_for_run(db, context, active, [{**record, "cited": True}])
    assert quoted["marker"] == "[doc1]" and quoted["version_number"] == 1
    [partial] = await evidence_for_run(
        db, context, active, [{**record, "cited": True, "partial": True}]
    )
    assert "marker" not in partial
    assert (await client.delete(f"/api/conversations/{src}/artifacts/{aid}")).status_code == 204
    with pytest.raises(ResourceContextNotFoundError):
        await resumed.load([v1])
    [missing] = await evidence_for_run(db, context, active)
    assert missing == {"citation_id": item["citation_id"], "omitted_reason": "unavailable"}
    await conversation_run_service.transition_run(db, active, "completed")
    await db.commit()
    await conversation_run_queue_worker.dispatch_next_for_conversation(cid)
    await db.refresh(queued)
    assert queued.status == "failed"
