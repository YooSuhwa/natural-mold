"""Explicit organization and identity inputs for runtime credential resolution."""

from dataclasses import dataclass

from app.agent_runtime.identity import AgentRunIdentity
from app.authz.org_context import OrgContext


@dataclass(frozen=True, slots=True)
class AgentCredentialAccess:
    context: OrgContext
    identity: AgentRunIdentity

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
