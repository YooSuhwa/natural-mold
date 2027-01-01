from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, field_validator

from app.schemas.agent import AgentUpdate


class PreviewContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry: Literal["chat", "trigger"] = "chat"
    timezone: str = "UTC"
    research_mode: Literal["standard", "extended", "deep"] | None = None

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value: str) -> str:
        try:
            return ZoneInfo(value).key
        except ZoneInfoNotFoundError:
            raise ValueError("Invalid timezone") from None


class PreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: UUID | None = None
    draft: AgentUpdate
    context: PreviewContext = PreviewContext()


type BlockOrigin = Literal[
    "author",
    "rules",
    "files",
    "skills",
    "unchecked_skills",
    "tools",
    "memory",
    "team",
    "privacy",
    "chat",
    "profile",
    "other",
]


class PreviewBlock(BaseModel):
    origin: BlockOrigin
    text: str


class PreviewOutput(BaseModel):
    estimated: bool = True
    version: str | None
    blocks: list[PreviewBlock]
    tools: list[dict[str, str]]
    excluded: list[dict[str, str]]
    warnings: list[str]
    estimated_tokens: int
