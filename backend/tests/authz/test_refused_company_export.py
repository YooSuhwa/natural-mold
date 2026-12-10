"""A raw company export cannot publish a refused turn through an indirect row or file."""

import json
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.guardrail_event import GuardrailEvent
from app.models.message_attachment import MessageAttachment
from app.models.message_event import MessageEventChunk
from app.services.platform.tenant_export_archive import write_archive
from tests.authz.i07_company_seed import seed_company


async def test_export_isolates_refused_history_and_preserves_detection_records(
    db: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    company = await seed_company(db, tmp_path, "masked")
    private = "private-refused-export-fixture"
    kind = "digest-only-test"
    attached = (
        await db.scalars(
            select(MessageAttachment).where(MessageAttachment.tenant_id == company.tenant_id)
        )
    ).one()
    conversation_id = attached.conversation_id
    await db.execute(update(ConversationRun).values(is_active=False, status="completed"))
    db.add(
        GuardrailEvent(
            tenant_id=company.tenant_id,
            conversation_id=conversation_id,
            template="test",
            template_version=1,
            stage="llm_send",
            rule="secrets",
            entity=kind,
            action="block",
            count=1,
        )
    )
    await db.execute(
        update(MessageEventChunk)
        .where(MessageEventChunk.conversation_id == conversation_id)
        .values(events=[{"text": private}])
    )
    await db.execute(
        update(Conversation).where(Conversation.id == conversation_id).values(title=private)
    )
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    stored = tmp_path / "uploads" / "tenants" / str(company.tenant_id) / "payload"
    stored.parent.mkdir(parents=True)
    stored.write_text(private)
    attached.storage_path = str(stored)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    artifact = (
        tmp_path
        / "artifacts"
        / "tenants"
        / str(company.tenant_id)
        / "conversations"
        / str(conversation_id)
        / "v1"
        / "out"
    )
    artifact.parent.mkdir(parents=True)
    artifact.write_text(private)
    await db.commit()

    target = tmp_path / "output.zip"
    await write_archive(db, company.tenant_id, target)
    with ZipFile(target) as archive:
        for name in archive.namelist():
            assert private.encode() not in archive.read(name), name
        assert json.loads(archive.read("manifest.json"))["withheld_conversation_count"] == 1
        assert kind.encode() in archive.read("tables/guardrail_events.jsonl")
        assert len(archive.read("tables/conversations.jsonl").splitlines()) == 2
        assert len(archive.read("tables/conversation_run_metrics.jsonl").splitlines()) == 2
