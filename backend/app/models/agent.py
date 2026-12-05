from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.agent_runtime.identity import AGENT_IDENTITY_FIXED, make_agent_runtime_name
from app.database import Base
from app.models.mcp_tool import AgentMcpToolLink
from app.models.resource_scope import RequiredOrgScope, resource_scope_constraints
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink

if TYPE_CHECKING:
    from app.models.agent_subagent import AgentSubAgentLink
    from app.models.agent_workflow import AgentWorkflowLink

# Runtime profile (skill-studio phase 1, AD-1). ``standard`` rows are normal
# user agents; anything else is a hidden per-user runtime row that must be
# excluded from every user-facing enumeration surface (list/summary/usage/
# navigator/...) and rejected (404) by PUT/DELETE.
AGENT_RUNTIME_PROFILE_STANDARD = "standard"
AGENT_RUNTIME_PROFILE_SKILL_BUILDER = "skill_builder"
AGENT_RUNTIME_PROFILE_BUILDER = "agent_builder"
AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT = "assistant_edit"
AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT = "workflow_editor"
AGENT_RUNTIME_PROFILES = (
    AGENT_RUNTIME_PROFILE_STANDARD,
    AGENT_RUNTIME_PROFILE_SKILL_BUILDER,
    AGENT_RUNTIME_PROFILE_BUILDER,
    AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT,
    AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT,
)


class Agent(RequiredOrgScope, Base):
    __tablename__ = "agents"
    __table_args__ = (
        *resource_scope_constraints("agents", system=False),
        UniqueConstraint("id", "org_id", "tenant_id", name="uq_agents_room_scope"),
        CheckConstraint(
            "monthly_spend_limit IS NULL OR monthly_spend_limit >= 0",
            name="ck_agents_monthly_spend_limit",
        ),
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_agents_archived_by", ondelete="SET NULL"), nullable=True
    )
    monthly_spend_limit: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", name="fk_agents_owner_restrict", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    runtime_name: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    identity_mode: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=AGENT_IDENTITY_FIXED,
        server_default=AGENT_IDENTITY_FIXED,
    )
    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("models.id"), nullable=False)
    # Optional FK to the Credential supplying the LLM API key. SET NULL on
    # credential delete so the agent stays editable but inactive until rebound.
    llm_credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="SET NULL"), nullable=True
    )
    # F-01 (m86, 10.6): who attached ``llm_credential_id`` (the delegator re-checked).
    llm_credential_delegated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_agents_llm_credential_delegated_by", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    runtime_profile: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=AGENT_RUNTIME_PROFILE_STANDARD,
        server_default=AGENT_RUNTIME_PROFILE_STANDARD,
    )
    is_favorite: Mapped[bool] = mapped_column(default=False, nullable=False)
    model_params: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    middleware_configs: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, default=list
    )
    # M71 additive policy storage. ``NULL`` means the exact pre-M71 runtime
    # graph and is resolved internally as the legacy-compatible policy.
    runtime_policy: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    opener_questions: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=list)
    # Ordered fallback model ids (stringified UUIDs). Tried in sequence when
    # the primary ``model_id`` raises a transient/auth error during
    # ``create_chat_model_with_fallback``. ``None`` and ``[]`` both mean
    # "no fallback" — the runtime then surfaces the original error.
    model_fallback_list: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    image_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    office_appearance: Mapped[dict[str, str] | None] = mapped_column(JSON(none_as_null=True))
    office_appearance_version: Mapped[int] = mapped_column(default=0, server_default="0")
    template_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("templates.id"))
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        onupdate=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="agents", foreign_keys=[user_id])  # type: ignore[name-defined]
    model: Mapped[Model] = relationship()  # type: ignore[name-defined]
    # The Credential providing the LLM API key. ``lazy='select'`` so callers
    # explicitly opt into the join via ``selectinload``.
    llm_credential: Mapped[Credential | None] = relationship(  # type: ignore[name-defined]  # noqa: F821
        "Credential", lazy="select", foreign_keys="[Agent.llm_credential_id]"
    )
    tool_links: Mapped[list[AgentToolLink]] = relationship(
        cascade="all, delete-orphan",
    )
    mcp_tool_links: Mapped[list[AgentMcpToolLink]] = relationship(
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    skill_links: Mapped[list[AgentSkillLink]] = relationship(
        cascade="all, delete-orphan",
    )
    # Published workflows this agent may call as chat tools (workflow-tool-plan).
    workflow_links: Mapped[list[AgentWorkflowLink]] = relationship(
        "AgentWorkflowLink",
        cascade="all, delete-orphan",
        order_by="AgentWorkflowLink.position",
        lazy="selectin",
    )
    sub_agent_links: Mapped[list[AgentSubAgentLink]] = relationship(
        "AgentSubAgentLink",
        foreign_keys="[AgentSubAgentLink.parent_agent_id]",
        cascade="all, delete-orphan",
        order_by="AgentSubAgentLink.position",
        lazy="selectin",
    )
    conversations: Mapped[list[Conversation]] = relationship(  # type: ignore[name-defined]
        back_populates="agent", passive_deletes="all", foreign_keys="[Conversation.agent_id]"
    )

    @property
    def tools(self) -> list[Tool]:  # type: ignore[name-defined]
        """Convenience property: list of Tool objects (backward compat)."""
        return [link.tool for link in self.tool_links]


@event.listens_for(Agent, "before_insert")
def _ensure_agent_identity_defaults(_mapper: object, _connection: object, target: Agent) -> None:
    if target.id is None:
        target.id = uuid.uuid4()
    if not target.runtime_name:
        target.runtime_name = make_agent_runtime_name(target.id)
    if not target.identity_mode:
        target.identity_mode = AGENT_IDENTITY_FIXED
