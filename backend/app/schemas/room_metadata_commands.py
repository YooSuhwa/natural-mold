"""Typed edits to the room's shared title, purpose and instructions."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, Field, field_validator, model_validator

from app.schemas.room_command_base import RoomCommandBase


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Room text must contain a non-whitespace character")
    return value


class _VersionedRoomSetting(RoomCommandBase):
    expected_version: int = Field(alias="expectedVersion", ge=0, le=2_147_483_646, strict=True)


class RoomMetadataCommand(_VersionedRoomSetting):
    operation: Literal["room_metadata"]
    field: Literal["name", "purpose"]
    text: Annotated[str, Field(min_length=1, max_length=2000), AfterValidator(_nonblank)]

    @model_validator(mode="after")
    def name_fits_room(self) -> Self:
        if self.field == "name" and len(self.text) > 200:
            raise ValueError("Room names allow at most 200 characters")
        return self


class RoomInstructionsCommand(_VersionedRoomSetting):
    operation: Literal["room_instructions"]
    text: Annotated[str, Field(min_length=1, max_length=16000), AfterValidator(_nonblank)]
    file_version_ids: tuple[UUID, ...] = Field(default=(), alias="fileVersionIds", max_length=16)

    @field_validator("file_version_ids")
    @classmethod
    def distinct_versions(cls, value: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(value) != len(set(value)):
            raise ValueError("Each room file version may only be selected once")
        return tuple(sorted(value))


RoomSettingCommand = RoomMetadataCommand | RoomInstructionsCommand
