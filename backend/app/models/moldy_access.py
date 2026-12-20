from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.moldy import OWNER, Owned, active_index, owned_fk, owner_key


class AccessPreference(Owned, Base):
    __tablename__ = "moldy_access_preferences"
    __table_args__ = (
        owned_fk("moldy_profiles", "profile_id"),
        owner_key(),
        UniqueConstraint(*OWNER, "profile_id", "main_conversation_id", "main_generation"),
        CheckConstraint("preferred IN ('read_only','standard')"),
        CheckConstraint("main_generation >= 0 AND version > 0 AND read_epoch >= 0"),
    )
    profile_id: Mapped[UUID]
    main_conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    main_generation: Mapped[int]
    preferred: Mapped[str] = mapped_column(String(12), default="standard")
    version: Mapped[int] = mapped_column(default=1)
    read_epoch: Mapped[int] = mapped_column(default=0)
    defer_bundle: Mapped[bool] = mapped_column(default=False, server_default=false())


class AccessSession(Owned, Base):
    __tablename__ = "moldy_access_sessions"
    __table_args__ = (
        owned_fk("moldy_access_preferences", "preference_id"),
        active_index(
            "uq_moldy_access_grant",
            "preference_id",
            "login_id",
            condition="confirmed_at IS NOT NULL AND revoked_at IS NULL",
        ),
        Index("ix_moldy_access_expiry", "expires_at"),
        Index("ix_moldy_access_login", "login_id"),
        CheckConstraint("login_epoch >= 0 AND context_revision > 0"),
        CheckConstraint("confirmed_at IS NULL OR confirmed_at < preview_expires_at"),
        CheckConstraint("confirmed_at IS NULL OR confirmed_at < expires_at"),
    )
    preference_id: Mapped[UUID]
    login_id: Mapped[UUID] = mapped_column(ForeignKey("login_sessions.id", ondelete="CASCADE"))
    login_epoch: Mapped[int]
    context_revision: Mapped[int]
    revision: Mapped[str] = mapped_column(String(64))
    policy_digest: Mapped[str] = mapped_column(String(64))
    scope_digest: Mapped[str] = mapped_column(String(64))
    action_id: Mapped[str] = mapped_column(String(64))
    preview_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccessInput(Owned, Base):
    __tablename__ = "moldy_access_inputs"
    __table_args__ = (
        owned_fk("moldy_access_preferences", "preference_id"),
        CheckConstraint("effective IN ('read_only','standard','full')"),
        CheckConstraint("effective <> 'full' OR grant_id IS NOT NULL"),
        CheckConstraint("read_epoch >= 0"),
    )
    preference_id: Mapped[UUID]
    input_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversation_run_inputs.id", ondelete="CASCADE"), unique=True
    )
    effective: Mapped[str] = mapped_column(String(12))
    revision: Mapped[str] = mapped_column(String(64))
    grant_id: Mapped[UUID | None]
    read_epoch: Mapped[int]
    policy_digest: Mapped[str] = mapped_column(String(64))
    scope_digest: Mapped[str] = mapped_column(String(64))


class PrivateDraft(Owned, Base):
    __tablename__ = "moldy_private_drafts"
    __table_args__ = (
        owned_fk("moldy_access_preferences", "preference_id"),
        UniqueConstraint("preference_id", "command_id"),
        Index("ix_moldy_private_drafts_list", "preference_id", "created_at"),
    )
    preference_id: Mapped[UUID]
    command_id: Mapped[UUID]
    content_digest: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    encrypted: Mapped[str]
