from __future__ import annotations

import uuid
from datetime import UTC, datetime

from pydantic import JsonValue
from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    avatar_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'auto'"), default="auto"
    )
    avatar_initials: Mapped[str | None] = mapped_column(String(4), nullable=True)
    avatar_color: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'mint'"), default="mint"
    )
    avatar_image_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    avatar_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )

    # ----- ADR-016: Multi-user auth columns -----
    # ``hashed_password`` is nullable so OAuth-only users (Phase 2) can exist
    # without a password. MVP register flow always sets it.
    hashed_password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true"), default=True
    )
    is_super_user: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    failed_login_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Phase 2 (email verification, password reset) — columns reserved now to
    # avoid a follow-up migration. MVP keeps them NULL.
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    email_verify_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    email_verify_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    password_reset_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    password_reset_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_active_org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "organizations.id",
            name="fk_users_last_active_org",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    # The user's own choices among registered settings (``app.feature_settings``).
    preferences: Mapped[dict[str, JsonValue]] = mapped_column(
        JSON, nullable=False, default=dict, server_default="{}"
    )

    @property
    def avatar_image_url(self) -> str | None:
        if not self.avatar_image_path:
            return None
        stamp = int(self.avatar_updated_at.timestamp()) if self.avatar_updated_at else 0
        return f"/api/auth/me/avatar-image?t={stamp}"

    agents: Mapped[list[Agent]] = relationship(  # type: ignore[name-defined]
        back_populates="user", foreign_keys="Agent.user_id", passive_deletes="all"
    )
    builder_sessions: Mapped[list[BuilderSession]] = relationship(  # type: ignore[name-defined]
        back_populates="user", cascade="all, delete-orphan"
    )
    refresh_tokens: Mapped[list[RefreshToken]] = relationship(  # type: ignore[name-defined]
        back_populates="user", cascade="all, delete-orphan"
    )
