"""Server-issued authority for one hidden conversation and one assignment attempt."""

from dataclasses import InitVar, dataclass
from typing import Literal
from uuid import UUID

from app.agent_runtime.identity import AgentRunSource
from app.authz.org_context import OrgContext


class _RoomIssuer:
    pass


_ISSUER = _RoomIssuer()


@dataclass(frozen=True, slots=True, kw_only=True)
class RoomExecutionContext(OrgContext):
    room_id: UUID
    request_id: UUID
    task_id: UUID
    assignment_id: UUID
    binding_id: UUID
    conversation_id: UUID
    agent_id: UUID
    room_agent_id: UUID
    member_period_id: UUID
    agent_owner_user_id: UUID
    identity_mode: str
    credential_subject_user_id: UUID
    attempt_no: int
    instruction_version_id: UUID | None = None
    control_version: int | None = None
    automation_event_id: UUID | None = None
    allowed_connection_ids: str | None = None
    policy_version: int | None
    policy_hash: str | None
    question_id: UUID | None
    approval_id: UUID | None
    input_id: UUID | None
    run_id: UUID | None
    access: Literal["execute", "decision", "history"]
    issuer: InitVar[_RoomIssuer]

    def __post_init__(self, issuer: _RoomIssuer) -> None:
        if issuer is not _ISSUER:
            raise ValueError("room execution authority must be resolved from persisted work")

    @property
    def allowed_connections(self) -> frozenset[UUID] | None:
        if self.automation_event_id is None:
            return None
        return frozenset(UUID(raw) for raw in (self.allowed_connection_ids or "").split(",") if raw)

    @property
    def root_source(self) -> AgentRunSource:
        return (
            AgentRunSource.TRIGGER if self.automation_event_id is not None else AgentRunSource.CHAT
        )

    @property
    def attribution_source(self) -> Literal["TRIGGER", "CHAT"]:
        return "TRIGGER" if self.automation_event_id is not None else "CHAT"

    @property
    def invoker(self) -> Literal["schedule", "user"]:
        return "schedule" if self.automation_event_id is not None else "user"

    @property
    def human_caller(self) -> UUID | None:
        return None if self.automation_event_id is not None else self.user_id
