from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Target(Part):
    key: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
    kind: Literal["agent", "skill", "tool", "mcp_tool", "room"]
    id: UUID
    revision: str = Field(min_length=1, max_length=128)


class Feature(Part):
    key: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
    kind: Literal["feature"]
    id: Literal["agent.draft", "task.start"]
    revision: Literal["1"]


class Inline(Part):
    ref: str
    display: str = Field(min_length=1, max_length=256)


class Text(Part):
    text: str = Field(min_length=1, max_length=16000)


class Resource(Part):
    resource_index: int = Field(alias="resourceIndex", strict=True, ge=0, lt=8)
    display: str = Field(min_length=1, max_length=256)


class ComposerRefs(Part):
    version: StrictInt = Field(ge=1, le=1)
    bindings: list[Target | Feature] = Field(max_length=8)
    segments: list[Inline | Text | Resource] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def isolated_keys(self) -> Self:
        keys = {b.key for b in self.bindings}
        actual = {s.ref for s in self.segments if isinstance(s, Inline)}
        identities = {(b.kind, b.id, b.revision) for b in self.bindings}
        if not (len(keys) == len(self.bindings) == len(identities)) or keys != actual:
            raise ValueError("Unbound selection")
        if not keys and not any(isinstance(s, Resource) for s in self.segments):
            raise ValueError("Empty selection")
        return self

    def matches(self, text: str, resources: int) -> bool:
        return (
            resources + len(self.bindings) <= 8
            and all(s.resource_index < resources for s in self.segments if isinstance(s, Resource))
            and "".join(s.text if isinstance(s, Text) else s.display for s in self.segments) == text
        )
