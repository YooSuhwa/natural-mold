"""Keep unchecked or refused conversation data out of a company-wide raw database dump.

Event chunks, retained checkpoint branches and binary files may each carry an earlier turn.
They cannot be sanitized as if they were an ordered list of messages. Exclude these raw
copies and their dependent rows for the affected conversations. Detection records are
digest-only and stay available for the company's audit.
"""

from collections.abc import Iterable
from pathlib import Path
from uuid import UUID

from sqlalchemy import ColumnElement, Table, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlalchemy.sql.selectable import CTE

from app.config import settings
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.guardrail_event import GuardrailEvent
from app.services.conversation_run_delivery import REFUSED_INPUT_PREVIEW
from app.services.platform.tenant_files import CompanyFiles, export_entries, local_path


def protected_conversations(tenant_id: UUID) -> Select[tuple[UUID]]:
    runs = select(ConversationRun.conversation_id).where(
        or_(
            ConversationRun.is_active.is_(True),
            ConversationRun.input_preview == REFUSED_INPUT_PREVIEW,
            ConversationRun.error_code == "model_refused",
        )
    )
    blocks = select(GuardrailEvent.conversation_id).where(
        GuardrailEvent.tenant_id == tenant_id, GuardrailEvent.action == "block"
    )
    return select(Conversation.id).where(
        Conversation.tenant_id == tenant_id,
        or_(Conversation.id.in_(runs), Conversation.id.in_(blocks)),
    )


def safe_sources(
    sources: Iterable[tuple[Table, ColumnElement[bool]]], protected: Select[tuple[UUID]]
) -> list[tuple[Table, ColumnElement[bool]]]:
    """Follow primary-key references so opaque derived rows cannot reintroduce a body."""
    sources = list(sources)
    excluded: dict[str, CTE] = {}
    safe = []
    for table, scope in sources:
        if table.name == "conversations":
            denied = table.c.id.in_(protected)
        else:
            links = [
                fk.parent.in_(select(excluded[fk.column.table.name].c.id))
                for fk in table.foreign_keys
                if fk.column.table.name in excluded and fk.column.name == "id"
            ]
            if not links or table.name == "guardrail_events":
                safe.append((table, scope))
                continue
            denied = or_(*links)
        # SQL NOT IN returns UNKNOWN for a NULL FK. IS NOT TRUE keeps unrelated rows.
        safe.append((table, scope & denied.is_not(True)))
        if "id" in table.c:
            excluded[table.name] = select(table.c.id).where(denied).cte(f"excluded_{table.name}")
    return safe


async def artifact_paths(
    db: AsyncSession, tenant_id: UUID, protected: Select[tuple[UUID]]
) -> set[Path]:
    keys = await db.scalars(
        select(ArtifactVersion.object_key)
        .join(ConversationArtifact, ConversationArtifact.id == ArtifactVersion.artifact_id)
        .where(
            ConversationArtifact.tenant_id == tenant_id,
            ConversationArtifact.conversation_id.not_in(protected),
            ArtifactVersion.storage_provider == "local",
        )
    )
    root = Path(settings.artifact_storage_dir)
    return {(root / key).resolve() for key in keys}


def safe_files(
    files: CompanyFiles, protected: set[UUID], artifacts: set[Path]
) -> list[tuple[str, Path]]:
    """Use the same DB snapshot for conversation bytes as for the table rows.

    The catch-all company folder walk might see an unindexed upload or a new artifact
    produced by a run which started after the snapshot. Only copy immutable blobs known
    in that snapshot, even when they are reached by another archive path.
    """
    denied = {
        path.resolve()
        for item in files.conversations
        if item.conversation_id in protected
        for raw in item.attachment_paths
        if (path := local_path(raw)) is not None
    }
    uploads = {path.resolve() for _, path in files.attachments} - denied
    artifact_trees = [Path(settings.artifact_storage_dir).resolve() / "conversations"]
    artifact_trees.extend(
        root / "conversations" for name, root in files.company_dirs if name == "artifacts"
    )
    result = []
    for entry, path in export_entries(files):
        canonical = path.resolve()
        if canonical in denied:
            continue
        if (
            entry.startswith(("files/company/uploads/", "files/attachments/"))
            and canonical not in uploads
        ):
            continue
        is_artifact = any(canonical.is_relative_to(root) for root in artifact_trees)
        if is_artifact and canonical not in artifacts:
            continue
        result.append((entry, path))
    return result
