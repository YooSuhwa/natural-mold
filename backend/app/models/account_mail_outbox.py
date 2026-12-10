from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AccountMailOutbox(Base):
    __tablename__ = "account_mail_outbox"
    __table_args__ = (Index("ix_account_mail_outbox_due", "due_at", "id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_id: Mapped[UUID] = mapped_column(index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    encrypted_message: Mapped[str] = mapped_column(Text)
    key_id: Mapped[str] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
