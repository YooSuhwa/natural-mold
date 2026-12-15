"""Immutable publication receipt. Status and scope follow the parent artifact."""

import uuid
from typing import Any

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class DocumentGenerationOutput(Base):
    __tablename__ = "document_generation_outputs"
    __table_args__ = (
        UniqueConstraint("run_id", "output_id", name="uq_document_generation_run_output"),
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversation_artifacts.id", ondelete="CASCADE"), primary_key=True
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artifact_versions.id", ondelete="CASCADE")
    )
    run_id: Mapped[str] = mapped_column(String(64))
    output_id: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    checked_sha256: Mapped[str] = mapped_column(String(64))
    generator_build: Mapped[str] = mapped_column(String(80))
    spec_revision: Mapped[int]
    validation: Mapped[dict[str, Any]] = mapped_column(JSON)
