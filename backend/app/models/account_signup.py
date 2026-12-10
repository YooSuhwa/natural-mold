from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SignupChallenge(Base):
    __tablename__ = "account_signup_challenges"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(255), index=True)
    encrypted_profile: Mapped[str] = mapped_column(Text)
    code_digest: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    code_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resend_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccountMailLimit(Base):
    __tablename__ = "account_mail_limits"

    bucket: Mapped[str] = mapped_column(String(96), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    count: Mapped[int]
