"""Immutable file-version selections owned by one version of the room instructions."""

from uuid import UUID

from sqlalchemy import ForeignKeyConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.resource_scope import RequiredOrgScope
from app.models.room import _room_fk


class RoomInstructionFile(RequiredOrgScope, Base):
    __tablename__ = "room_instruction_files"
    __table_args__ = (
        _room_fk("room_instruction_files"),
        ForeignKeyConstraint(
            ["room_id", "instruction_version_id"],
            ["room_instruction_versions.room_id", "room_instruction_versions.id"],
            name="fk_room_instruction_file_instructions",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_id", "file_version_id"],
            ["room_file_versions.room_id", "room_file_versions.id"],
            name="fk_room_instruction_file_version",
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("ix_room_instruction_files_tenant", "tenant_id", "room_id"),
        Index("ix_room_instruction_files_version", "room_id", "file_version_id"),
    )

    instruction_version_id: Mapped[UUID] = mapped_column(primary_key=True)
    file_version_id: Mapped[UUID] = mapped_column(primary_key=True)
    room_id: Mapped[UUID] = mapped_column()
