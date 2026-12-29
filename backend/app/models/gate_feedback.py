"""One decision per detected type, message and reviewer, without message content."""

from uuid import UUID

from sqlalchemy import ForeignKey, PrimaryKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created, Identity


class GateFeedback(Identity, Created, Base):
    __tablename__ = "gate_feedback"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_gate_feedback"),
        UniqueConstraint("audit_event_id", "entity", "user_id", name="uq_gate_feedback_once"),
    )
    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE", name="fk_gate_feedback_tenant")
    )
    audit_event_id: Mapped[UUID]
    entity: Mapped[str] = mapped_column(String(40))
    correct: Mapped[bool]
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", name="fk_gate_feedback_user")
    )
