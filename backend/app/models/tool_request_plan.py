from uuid import UUID

from sqlalchemy import ForeignKeyConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import org_fk


class ToolRequestPlan(Base):
    __tablename__ = "tool_request_plans"
    __table_args__ = (
        org_fk("tool_request_plans"),
        ForeignKeyConstraint(
            ["tenant_id", "scope_kind", "org_id", "request_id"],
            [
                "execution_requests.tenant_id",
                "execution_requests.scope_kind",
                "execution_requests.scope_id",
                "execution_requests.request_id",
            ],
            ondelete="CASCADE",
        ),
    )
    request_id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    org_id: Mapped[UUID]
    scope_kind: Mapped[str] = mapped_column(default="org")
    basic_version: Mapped[int]
    search_version: Mapped[int]
    search_digest: Mapped[str | None]
