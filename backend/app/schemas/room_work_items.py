"""Current readable work in one Room, counted in the same units as its lists."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.schemas.room import RoomTimestamp
from app.schemas.room_authors import RoomTimelineAuthor
from app.schemas.room_collaboration import RoomCollaborationPlan
from app.schemas.room_files import RoomFileView
from app.schemas.room_handoff import RoomHandoff
from app.schemas.room_timeline import RoomPeerExchange, RoomPlanProgress, RoomTimelineAssignment

WorkGroup = Literal["unassigned", "waiting", "decisions"]
WorkKind = Literal[
    "unassigned",
    "queued",
    "waiting",
    "question",
    "approval",
    "connection",
    "result_unknown",
    "result_review",
    "file_review",
    "proposal",
]


class RoomProposalExecution(BaseModel):
    identity_mode: Literal["fixed", "per_user"]
    models: int
    tools: int
    mcp_servers: int
    skills: int


class RoomProposalPreview(BaseModel):
    target: RoomTimelineAuthor
    execution: list[RoomProposalExecution]
    zero_cost: bool
    max_cost_usd: str | None


class RoomRoutingThread(BaseModel):
    thread_id: UUID
    message_id: UUID


class RoomRoutingChoices(BaseModel):
    plan: RoomCollaborationPlan | None = None
    plan_token: str | None = None
    candidate_ids: list[UUID]
    can_invite: bool
    can_request_opinions: bool = False
    no_action_suggested: bool = False
    recommended_id: UUID | None = None
    existing_task_id: UUID | None = None
    existing_thread: RoomRoutingThread | None = None


class RoomWorkItem(BaseModel):
    kind: WorkKind
    target_id: UUID
    thread_id: UUID
    message_label: str
    message_id: UUID
    request_id: UUID
    task_id: UUID
    assignment_id: UUID | None = None
    assignee: RoomTimelineAuthor | None = None
    attempt_no: int | None = None
    detail_allowed: bool = False
    proposal: RoomProposalPreview | None = None
    can_build_agent: bool = False
    can_retry: bool = False
    routing_choices: RoomRoutingChoices | None = None


class RoomWorkItemPage(BaseModel):
    group: WorkGroup
    total: int
    items: list[RoomWorkItem]


class RoomActiveCollaboration(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    request_id: UUID
    peer_exchanges: list[RoomPeerExchange] = Field(
        default_factory=list, exclude_if=lambda rows: not rows
    )
    plan_step: RoomPlanProgress | None = None
    handoff: RoomHandoff | None = None

    @classmethod
    def from_assignment(cls, entry: RoomTimelineAssignment) -> Self | None:
        plan_step = entry.plan_step if entry.detail_allowed else None
        handoff = entry.handoff if entry.detail_allowed else None
        if not (entry.peer_exchanges or plan_step or handoff):
            return None
        return cls(
            request_id=entry.request_id,
            peer_exchanges=[
                peer.model_copy(update={"question": None, "reply": None})
                for peer in entry.peer_exchanges
            ],
            plan_step=plan_step,
            handoff=handoff,
        )


class RoomActiveAssignment(BaseModel):
    assignment_id: UUID
    task_id: UUID
    message_id: UUID
    attempt_no: int
    version: int
    status: Literal["queued", "running", "waiting"]
    assignee: RoomTimelineAuthor
    wait_reason: str | None = None
    detail_allowed: bool
    can_decide: Literal[True] | None = None
    collaboration: RoomActiveCollaboration | None = None
    thread_id: UUID | None = None
    message_label: str | None = None


class RoomActiveAssignments(BaseModel):
    items: list[RoomActiveAssignment]


class OfficeCollaborationAssignments(BaseModel):
    assignments: list[RoomTimelineAssignment]


class RoomAgentWork(BaseModel):
    assignment: RoomTimelineAssignment
    thread_id: UUID
    message_label: str
    current: bool
    created_at: RoomTimestamp
    updated_at: RoomTimestamp
    result_ids: list[UUID]
    files: list[RoomFileView]


class RoomAgentWorkPage(BaseModel):
    items: list[RoomAgentWork]
    has_more: bool
