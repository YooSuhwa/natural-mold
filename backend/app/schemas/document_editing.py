"""Contracts for the optional editor. Existing revision requests stay unchanged."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

EDITOR_PROTOCOL = 1
MAX_EDIT_BYTES = 20 * 1024**2
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class EditorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DirectEdit(EditorInput):
    target_conversation_id: UUID
    base_version_id: UUID
    request_id: UUID
    session_id: UUID
    base_sha256: Sha256
    file_sha256: Sha256
    operation: Literal["direct_edit"]


class ReplaceText(EditorInput):
    op: Literal["replace_text"]
    target_id: UUID
    value: str = Field(max_length=4000)


class SelectionEdit(EditorInput):
    alias: str = Field(pattern=r"^doc[1-9][0-9]{0,5}$")
    operations: list[ReplaceText] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        if len({op.target_id for op in self.operations}) != len(self.operations):
            raise ValueError("Duplicate edit target")
        return self


class TextReplacement(EditorInput):
    before: str = Field(min_length=1, max_length=4000)
    value: str = Field(max_length=4000)
