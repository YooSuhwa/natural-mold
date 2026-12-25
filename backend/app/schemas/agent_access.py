"""Agent responses outside ``AUTHZ_MODE=legacy`` (plan 9.1, 10.3, S20).

Legacy mode keeps returning the unchanged ``AgentResponse``/``AgentSummaryResponse``
bodies. Shadow and enforce modes add ``my_permissions``; a viewer without
``can_view_config`` receives ``AgentRunnerView`` (no settings, prompts, tools or traces).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.schemas.agent import AgentResponse, AgentSummaryResponse


class AgentAccessResponse(AgentResponse):
    my_permissions: list[str]
    owner_only_settings: list[str] = Field(default_factory=list)
    """What this viewer cannot change because it belongs to the owner; empty for the owner."""
    owner_model_connected: bool = False
    """The owner connected a key an editor's choice of model must keep to."""
    shared_link_ids: list[uuid.UUID] = Field(default_factory=list)
    """Shown links to what someone else shared with the viewer."""
    hidden_links: dict[Literal["tool", "mcp_tool", "skill", "agent"], int] = Field(
        default_factory=dict
    )
    """How many links the viewer may not see, by kind. A save keeps them."""


class OwnerOnlyModelsResponse(BaseModel):
    """Models on the viewer's list that only the agent's owner may choose for it."""

    model_ids: list[uuid.UUID]
    fallback_ids: list[uuid.UUID]


class AgentSummaryAccessResponse(AgentSummaryResponse):
    my_permissions: list[str]


class AgentRunnerView(BaseModel):
    """Runner summary: name, description, icon, opener questions, owner, my level."""

    view: Literal["runner"] = "runner"
    moldy_home: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)
    id: uuid.UUID
    name: str
    description: str | None = None
    image_url: str | None = None
    opener_questions: list[str] | None = None
    owner_id: uuid.UUID
    is_favorite: bool = False
    unread_count: int = 0
    my_level: str | None
    my_permissions: list[str]


AgentDetail = Annotated[
    AgentAccessResponse | AgentRunnerView | AgentResponse, Field(union_mode="left_to_right")
]
AgentListItem = AgentDetail
AgentSummaryItem = Annotated[
    AgentSummaryAccessResponse | AgentSummaryResponse, Field(union_mode="left_to_right")
]
