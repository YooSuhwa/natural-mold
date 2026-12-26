"""LLM Model ORM — greenfield rewrite.

Drops ``api_key_encrypted`` (LLM API keys live in the new Credential domain
and are referenced via ``agents.llm_credential_id``) and ``provider_id``
(the ``llm_providers`` table is retired).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Model(Base):
    __tablename__ = "models"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_models_tenant", ondelete="RESTRICT"
        ),
        CheckConstraint("kind IN ('chat', 'embedding')", name="ck_models_kind"),
        CheckConstraint(
            "(kind = 'chat' AND embedding_dimensions IS NULL) OR "
            "(kind = 'embedding' AND embedding_dimensions IS NOT NULL"
            " AND embedding_dimensions BETWEEN 1 AND 4096)",
            name="ck_models_embedding_dimensions",
        ),
        {"extend_existing": True},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    model_name: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="chat", server_default="chat"
    )
    embedding_dimensions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_visible: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, server_default="true"
    )
    default_credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="SET NULL"),
        nullable=True,
    )
    cost_per_input_token: Mapped[Decimal | None] = mapped_column(Numeric(12, 8), nullable=True)
    cost_per_output_token: Mapped[Decimal | None] = mapped_column(Numeric(12, 8), nullable=True)
    cost_per_cache_read_token: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    cost_per_cache_write_token: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    retires_on: Mapped[date | None] = mapped_column(Date)
    successor_model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("models.id", ondelete="SET NULL")
    )
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_modalities: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    output_modalities: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    supports_vision: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    supports_function_calling: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    supports_reasoning: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )

    default_credential = relationship(
        "Credential",
        foreign_keys=[default_credential_id],
        lazy="select",
    )
