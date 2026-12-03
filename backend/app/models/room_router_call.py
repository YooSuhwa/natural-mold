"""Pre-assignment router charge claim; a provider can finish without reporting usage."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.organization_base import Created
from app.models.room import _room_fk, _RoomChild


class RoomRouterCall(_RoomChild, Created, Base):
    __tablename__ = "room_router_calls"
    __table_args__ = (
        _room_fk("room_router_calls"),
        ForeignKeyConstraint(
            ["request_id", "room_id"],
            ["room_requests.id", "room_requests.room_id"],
            name="fk_room_router_call_request",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["request_id", "requester_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_router_call_requester",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('pending','unmeasured','settled')", name="ck_room_router_status"
        ),
        CheckConstraint(
            "credential_scope IS NULL OR credential_scope IN ('personal','tenant')",
            name="ck_room_router_credential_scope",
        ),
        CheckConstraint(
            "(input_rate IS NULL OR input_rate >= 0) AND (output_rate IS NULL OR output_rate >= 0)",
            name="ck_room_router_rates",
        ),
        Index("ix_room_router_call_request", "room_id", "request_id", "status"),
    )

    request_id: Mapped[UUID] = mapped_column()
    requester_user_id: Mapped[UUID] = mapped_column()
    # Keep the billing snapshot if the catalog model is retired while the call is in flight.
    model_id: Mapped[UUID] = mapped_column()
    model_name: Mapped[str] = mapped_column(String(100))
    credential_scope: Mapped[str | None] = mapped_column(String(20))
    input_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    output_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
