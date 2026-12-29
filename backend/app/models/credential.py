"""Credential ORM — greenfield schema for the new credential domain.

Stores a single Cipher V2 blob (``data_encrypted``) plus enough metadata to
list, test, and rotate credentials without decrypting them.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.orm.attributes import flag_modified

from app.database import Base
from app.models.resource_scope import NullableOrgScope, resource_scope_constraints


class Credential(NullableOrgScope, Base):
    __tablename__ = "credentials"
    __table_args__ = (
        *resource_scope_constraints("credentials", system=True),
        CheckConstraint("scope IN ('personal','tenant','platform')", name="ck_credentials_scope"),
        CheckConstraint(
            "(is_system = false) OR (user_id IS NULL)",
            name="ck_credentials_system_user_null",
        ),
        {"extend_existing": True},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT", name="fk_credentials_owner_restrict"),
        nullable=True,
    )
    scope: Mapped[str] = mapped_column(String(20), nullable=False, server_default="personal")
    definition_key: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)

    data_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    key_id: Mapped[str] = mapped_column(String(16), nullable=False)
    field_keys: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=list)

    is_shared: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    allowed_hosts: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    expires_on: Mapped[date | None] = mapped_column(nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_test_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    connection_kept_at: Mapped[datetime | None] = mapped_column(nullable=True)

    @property
    def connection_revision(self) -> str:
        """The connection's version for a run's pins (a room run's connections, the recovery
        pin of an OAuth tool, a Room consent): ``updated_at``. An OAuth token refresh and the
        ``auth_needed`` mark of a refused token leave ``updated_at`` as it was
        (:meth:`keep_connection_revision`, ``mark_credential_auth_needed``), so another run's
        refresh (same account, new tokens) does not end a run. Any other write moves it
        (the ORM ``onupdate``, the previous release, raw SQL that sets ``updated_at``), a
        reconnect or a key rotation included. The previous release pins ``updated_at`` too,
        so both releases agree on every row. A room run's pin checks the status separately.
        """
        return self.updated_at.isoformat()

    def keep_connection_revision(self, revision_at: datetime) -> None:
        """Mark this write as a token refresh: ``updated_at`` stays ``revision_at`` (the
        value read before the write) and ``connection_kept_at`` records the refresh. Call
        it right before the commit; a later flush of the row moves ``updated_at``."""
        self.updated_at = revision_at
        self.connection_kept_at = datetime.now(UTC).replace(tzinfo=None)
        for name in ("updated_at", "connection_kept_at"):
            flag_modified(self, name)
