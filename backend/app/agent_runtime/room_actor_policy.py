"""Non-secret connection identities pinned for a Rooms graph participant."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from app.agent_runtime.identity import AgentRunIdentity

if TYPE_CHECKING:
    from app.agent_runtime.room_skill_connections import RoomSkillConnection


@dataclass(frozen=True, slots=True)
class RoomToolConnection:
    resource_id: UUID
    credential_id: UUID | None
    mcp_tool_id: UUID | None = None
    credential_mode: str = "none"
    revision: str | None = None
    allowed_hosts: tuple[str, ...] = ()
    registration_fingerprint: str | None = None
    approved_fingerprint: str | None = None
    clock_policy_digest: str | None = None
    news_policy_digest: str | None = None


@dataclass(frozen=True, slots=True)
class RoomModelConnection:
    model_id: UUID
    credential_id: UUID | None
    provider: str
    model_name: str
    route_digest: str
    credential_version: str | None
    model_default: UUID | None
    agent_binding: UUID | None = None
    inherited: bool = False


@dataclass(frozen=True, slots=True)
class RoomActorPolicy:
    identity: AgentRunIdentity
    models: tuple[RoomModelConnection, ...]
    tools: tuple[RoomToolConnection, ...]
    skill_ids: tuple[UUID, ...]
    skill_connections: tuple[RoomSkillConnection, ...]

    @property
    def model_id(self) -> UUID:
        return self.models[0].model_id
