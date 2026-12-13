"""Private copy provenance. The resource parents define owner and tenant scope."""

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class DocumentWorkingCopy(Base):
    __tablename__ = "document_working_copies"
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversation_artifacts.id", ondelete="CASCADE"), primary_key=True
    )
    source_attachment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message_attachments.id", ondelete="CASCADE"), index=True
    )
    source_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DocumentCopyRequest(Base):
    __tablename__ = "document_copy_requests"
    target_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    request_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversation_artifacts.id", ondelete="CASCADE"), index=True
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="CASCADE")
    )


class DocumentEditSession(Base):
    __tablename__ = "document_edit_sessions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversation_artifacts.id", ondelete="CASCADE"), index=True
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="CASCADE")
    )
    engine_build: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime]


class WorkingDocument(Base):
    __tablename__ = "working_documents"
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    branch: Mapped[str] = mapped_column(String(64), primary_key=True)
    generation: Mapped[int]
    policy: Mapped[str] = mapped_column(String(10))
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversation_artifacts.id", ondelete="SET NULL"), index=True
    )
    version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="SET NULL")
    )
    target_id: Mapped[uuid.UUID | None]
    selection_start: Mapped[int | None]
    selection_end: Mapped[int | None]


class DocumentImageLink(Base):
    __tablename__ = "document_image_links"
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="CASCADE"), primary_key=True
    )
    attachment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("message_attachments.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class DocumentConversionCancellation(Base):
    __tablename__ = "document_conversion_cancellations"
    target_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    request_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
