from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AccountMailSetting(Base):
    __tablename__ = "account_mail_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_account_mail_settings_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    candidate: Mapped[str | None] = mapped_column(Text)
    candidate_from: Mapped[str | None] = mapped_column(String(320))
    active: Mapped[str | None] = mapped_column(Text)
    active_from: Mapped[str | None] = mapped_column(String(320))
    candidate_key_id: Mapped[str | None] = mapped_column(String(32))
    active_key_id: Mapped[str | None] = mapped_column(String(32))
    test_digest: Mapped[str | None] = mapped_column(String(64))
    test_state: Mapped[str | None] = mapped_column(String(16))
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
