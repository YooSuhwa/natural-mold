from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, text, true
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Identity, Timestamps, org_fk

BINDING_RESOURCE_TYPES: Final = ("tool", "mcp_server")


class ResourceCredentialBinding(Identity, Timestamps, Base):
    __tablename__ = "resource_credential_bindings"
    __table_args__ = (
        org_fk("resource_credential_bindings", "CASCADE"),
        CheckConstraint(
            "resource_type IN ('tool','mcp_server')",
            name="ck_resource_credential_bindings_resource_type",
        ),
        Index(
            "uq_resource_credential_bindings_default",
            "org_id",
            "user_id",
            "resource_type",
            "resource_id",
            unique=True,
            postgresql_where=text("is_default"),
            sqlite_where=text("is_default"),
        ),
        Index(
            "uq_resource_credential_bindings_profile",
            "org_id",
            "user_id",
            "resource_type",
            "resource_id",
            "profile_id",
            unique=True,
        ),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", name="fk_resource_credential_bindings_user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    resource_type: Mapped[str] = mapped_column(String(20), nullable=False)
    resource_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    profile_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "connection_profiles.id",
            name="fk_resource_credential_bindings_profile_id",
            ondelete="RESTRICT",
        )
    )
    is_default: Mapped[bool] = mapped_column(default=True, server_default=true())
    credential_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "credentials.id",
            name="fk_resource_credential_bindings_credential_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )


__all__ = ["BINDING_RESOURCE_TYPES", "ResourceCredentialBinding"]
