"""Explicit organization and identity inputs for runtime credential resolution."""

from dataclasses import dataclass
from uuid import UUID

from app.agent_runtime.identity import AgentRunIdentity
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext


@dataclass(frozen=True, slots=True)
class AgentCredentialAccess:
    context: OrgContext
    identity: AgentRunIdentity

    @property
    def allowed_connections(self) -> frozenset[UUID] | None:
        ctx = self.context
        if isinstance(ctx, RoomExecutionContext) and ctx.automation_event_id is not None:
            return frozenset(
                UUID(raw) for raw in (ctx.allowed_connection_ids or "").split(",") if raw
            )
        return None

    def permits_connection(self, credential_id: UUID) -> bool:
        allowed = self.allowed_connections
        return allowed is None or credential_id in allowed

    @property
    def subject_context(self) -> OrgContext:
        """A credential account in the organization. Its identity cannot dispatch room work."""
        return OrgContext(
            self.context.org_id,
            self.context.tenant_id,
            self.identity.credential_subject_user_id,
            self.context.is_super_user
            and self.context.user_id == self.identity.credential_subject_user_id,
        )
