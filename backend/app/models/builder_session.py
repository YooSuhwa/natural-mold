"""BuilderSession DB model — Builder v2 빌드 세션 상태 저장."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.resource_scope import RequiredOrgScope, resource_scope_constraints
from app.schemas.builder import BuilderStatus


class BuilderSession(RequiredOrgScope, Base):
    __tablename__ = "builder_sessions"
    __table_args__ = resource_scope_constraints("builder_sessions", system=False)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    user_request: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=BuilderStatus.BUILDING, nullable=False)
    current_phase: Mapped[int] = mapped_column(default=0, nullable=False)
    project_path: Mapped[str] = mapped_column(String(500), default="", nullable=False)

    # Phase별 중간 결과 (JSON 컬럼)
    intent: Mapped[dict | None] = mapped_column(JSON)  # type: ignore[type-arg]
    tools_result: Mapped[list | None] = mapped_column(JSON)  # type: ignore[type-arg]
    middlewares_result: Mapped[list | None] = mapped_column(JSON)  # type: ignore[type-arg]
    system_prompt: Mapped[str | None] = mapped_column(Text)
    draft_config: Mapped[dict | None] = mapped_column(JSON)  # type: ignore[type-arg]

    # ``ON DELETE SET NULL`` — agent 가 삭제돼도 builder session 은 감사/
    # 히스토리 트레일 보존을 위해 살아남고 reference 만 끊는다. cascade 아님.
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    room_return_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("room_tasks.id", name="fk_builder_room_return", ondelete="SET NULL")
    )

    @property
    def has_room_return(self) -> bool:
        return self.room_return_task_id is not None

    error_message: Mapped[str | None] = mapped_column(Text)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "conversations.id", name="fk_builder_sessions_conversation_id", ondelete="SET NULL"
        ),
        unique=True,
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

    user: Mapped[User] = relationship(  # type: ignore[name-defined]
        back_populates="builder_sessions"
    )
