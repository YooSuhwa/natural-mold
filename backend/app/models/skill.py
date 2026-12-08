"""Skill ORM — greenfield rewrite + marketplace lineage (ADR-017 m41/m42).

A ``Skill`` row describes a user-owned skill the agent runtime can mount.
The legacy ``content`` text column is gone — text-kind skills now persist
their body to ``storage_path`` (a single file on disk) just like package-kind
skills (a directory tree). This unifies the two storage paths and lets the
runtime stream large skills without round-tripping through Postgres.

ADR-017 (m41) adds 12 marketplace lineage columns + (m42) ``AgentSkillLink.config``
JSON for per-agent overrides (credential bindings today, parameter overrides
in future slices).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.agent_link_delegation import AgentLinkDelegation
from app.models.resource_scope import NullableOrgScope, resource_scope_constraints


class AgentSkillLink(AgentLinkDelegation, Base):
    """Association: agent <-> skill.

    ``config`` (m42) carries agent-scoped overrides. Phase 1 uses it for
    credential bindings (`{"credential_bindings": {"<key>": "<credential-uuid>"}}`).
    """

    __tablename__ = "agent_skills"
    __table_args__ = {"extend_existing": True}

    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    skill_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("skills.id", ondelete="CASCADE"),
        primary_key=True,
    )

    config: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    skill: Mapped[Skill] = relationship(lazy="joined")


class Skill(NullableOrgScope, Base):
    __tablename__ = "skills"
    __table_args__ = (
        *resource_scope_constraints("skills", system=True),
        UniqueConstraint("org_id", "user_id", "slug", name="uq_skills_org_user_slug"),
        {"extend_existing": True},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", name="fk_skills_owner_restrict", ondelete="RESTRICT"), nullable=False
    )

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    slug: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="text", server_default="text"
    )

    storage_path: Mapped[str | None] = mapped_column(String(500), nullable=True)

    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    version: Mapped[str | None] = mapped_column(String(40), nullable=True)

    approval_default: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    package_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=dict)

    used_by_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    source_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_marketplace_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("marketplace_items.id", ondelete="SET NULL"), nullable=True
    )
    source_marketplace_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("marketplace_versions.id", ondelete="SET NULL"), nullable=True
    )
    source_commit: Mapped[str | None] = mapped_column(String(80), nullable=True)
    credential_requirements: Mapped[list | None] = mapped_column(JSON, nullable=True)
    execution_profile: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    current_revision_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    origin_kind: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="created_by_me",
        server_default="created_by_me",
    )
    origin_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    origin_marketplace_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("marketplace_items.id", ondelete="SET NULL"), nullable=True
    )
    origin_marketplace_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("marketplace_versions.id", ondelete="SET NULL"), nullable=True
    )
    is_dirty: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    last_modified_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )


SKILL_KINDS = ("text", "package")
