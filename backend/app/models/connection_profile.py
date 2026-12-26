from __future__ import annotations

from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Identity, Timestamps, org_fk


class ConnectionProfile(Identity, Timestamps, Base):
    __tablename__ = "connection_profiles"
    __table_args__ = (
        org_fk("connection_profiles", "CASCADE"),
        CheckConstraint(
            "status IN ('pending','active','auth_needed','revoked')",
            name="ck_connection_profiles_status",
        ),
        CheckConstraint(
            "(provider_key = 'moldy' AND (credential_id IS NOT NULL OR status = 'pending') "
            "AND external_account_ref IS NULL) OR "
            "(provider_key <> 'moldy' AND credential_id IS NULL)",
            name="ck_connection_profiles_owner",
        ),
        Index(
            "uq_connection_profiles_external_default",
            "org_id",
            "user_id",
            "provider_key",
            "definition_key",
            unique=True,
            postgresql_where=text("is_default AND provider_key <> 'moldy'"),
            sqlite_where=text("is_default AND provider_key <> 'moldy'"),
        ),
        UniqueConstraint(
            "org_id",
            "user_id",
            "provider_key",
            "definition_key",
            "label",
            name="uq_connection_profiles_label",
        ),
    )

    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", name="fk_connection_profiles_user_id_users", ondelete="CASCADE")
    )
    provider_key: Mapped[str] = mapped_column(String(40), default="moldy", server_default="moldy")
    definition_key: Mapped[str] = mapped_column(String(80))
    label: Mapped[str] = mapped_column(String(80))
    credential_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "credentials.id",
            name="fk_connection_profiles_credential_id_credentials",
            ondelete="RESTRICT",
        )
    )
    external_account_ref: Mapped[str | None] = mapped_column(String(200))
    account_hint: Mapped[str | None] = mapped_column(String(200))
    is_default: Mapped[bool] = mapped_column(default=False, server_default=false())
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    revision: Mapped[int] = mapped_column(default=1, server_default="1")
    credential_revision: Mapped[int] = mapped_column(default=1, server_default="1")
