"""Finalize attachments inside the same publication fence as real chat runs."""

from dataclasses import replace
from uuid import uuid4

import pytest
from langchain_core.messages import HumanMessage
from sqlalchemy import update

from app.agent_runtime.attachment_contract import ATTACHMENT_REFS_KEY
from app.authz.worker_conversation_scope import WorkerConversationTarget
from app.chat_recovery.fence import RunOwnershipLost, run_fence_scope
from app.models.message_attachment import MessageAttachment
from app.models.organization import OrganizationMember
from app.services import thread_branch_service
from app.services.conversation_run_delivery import _backfill_turn_attachments
from tests.execution_contract.test_chat import CTX
from tests.execution_contract.test_tool_plans import start
from tests.test_attachment_message_id_backfill import _tree


@pytest.mark.parametrize("outcome", ["linked", "lost", "revoked", "not_persisted", "ambiguous"])
async def test_fenced_upload_keeps_its_own_turn(db, monkeypatch, outcome):
    lost = outcome == "lost"
    _, run, fence = await start(db)
    target = WorkerConversationTarget(run.conversation_id, CTX)
    upload, other = uuid4(), uuid4()
    for key in (upload, other):
        db.add(
            MessageAttachment(
                id=key,
                user_id=CTX.user_id,
                tenant_id=CTX.tenant_id,
                org_id=CTX.org_id,
                conversation_id=run.conversation_id,
                filename="note.txt",
                mime_type="text/plain",
                size_bytes=3,
                storage_path=f"uploads/{key}",
                url=f"/api/uploads/{key}",
            )
        )
    if outcome == "revoked":
        await db.execute(
            update(OrganizationMember)
            .where(
                OrganizationMember.org_id == CTX.org_id,
                OrganizationMember.user_id == CTX.user_id,
            )
            .values(status="removed")
        )
    await db.commit()
    reads = []

    message = str(uuid4())

    async def history(_saver, thread_id, *, active_checkpoint_id):
        reads.append(thread_id)
        ids = [other] if outcome == "not_persisted" else [upload, other]
        if outcome == "ambiguous":
            ids.append(upload)
        return _tree(
            [
                HumanMessage(
                    content="upload",
                    id=message if i == 0 else str(uuid4()),
                    additional_kwargs={ATTACHMENT_REFS_KEY: [{"id": str(key)}]},
                )
                for i, key in enumerate(ids)
            ]
        )

    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: None)
    monkeypatch.setattr(thread_branch_service, "build_message_tree", history)
    with run_fence_scope(replace(fence, owner_token=uuid4()) if lost else fence):
        if lost or outcome == "revoked":
            with pytest.raises(RunOwnershipLost):
                await _backfill_turn_attachments(target, [upload])
        else:
            await _backfill_turn_attachments(target, [upload])

    assert reads == ([] if lost or outcome == "revoked" else [str(target.conversation_id)])
    db.expire_all()
    assert (await db.get_one(MessageAttachment, upload)).message_id == (
        message if outcome == "linked" else None
    )
    assert (await db.get_one(MessageAttachment, other)).message_id is None
