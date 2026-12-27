from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Requirement(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)
    logical_key: str = Field(pattern=r"^[a-z][a-z0-9._-]{0,79}$")
    kind: Literal["tool", "mcp"]
    target_id: UUID
    required: bool = Field(strict=True)
    exposure: Literal["skill"]
    operations: list[Literal["read", "write", "send", "delete"]] = Field(min_length=1, max_length=4)


class Requirements(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirements: list[Requirement] = Field(max_length=100)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({r.logical_key for r in self.requirements}) != len(self.requirements) or any(
            r.logical_key == "root" or len(set(r.operations)) != len(r.operations)
            for r in self.requirements
        ):
            raise ValueError("Duplicate requirement or operation")
        return self


class DeclaredMcpTool(BaseModel):
    origin: str
    tool: str


class DeclaredTool(BaseModel):
    """What the package asks for, with the rows its editor may save for it."""

    key: str
    definition_key: str | None
    mcp: DeclaredMcpTool | None
    required: bool
    reason: str | None
    candidates: list[Requirement]
    blocked: bool
    """The company turned off every tool that could answer it."""


class RequirementView(Requirements):
    etag: str
    revision_id: UUID | None
    affected_links: int
    unresolved: dict[str, str]
    declared: list[DeclaredTool]
    turned_off: list[UUID]
    """The chosen and matching tools the company's policy hides from every run."""
