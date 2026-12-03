"""Run-local feature settings captured from the already-locked company and organization."""

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import ExecutionTransactionProof
from app.config import settings
from app.conversation_runs.sources import INBOX_DELIVERY
from app.feature_settings import CHAT_STEER, decide, stored_values
from app.models.conversation_run import ConversationRun
from app.services.tenants.prompt_cache import selected_orgs

PROMPT_CACHE = "models.openai_prompt_cache"


def capture_run_features(proof: ExecutionTransactionProof, context: OrgContext) -> dict[str, bool]:
    tenant = proof.cursor.held_row(LockClass.TENANT, context.tenant_id)
    organization = proof.cursor.held_row(LockClass.ORGANIZATION, context.org_id)
    stored = stored_values(tenant.settings, organization.settings)
    return {
        CHAT_STEER: decide(CHAT_STEER, stored).value is True,
        INBOX_DELIVERY: settings.inbox_agent_sources_enabled,
        PROMPT_CACHE: context.org_id in selected_orgs(tenant.settings or {}),
    }


def run_feature(run: ConversationRun, key: str) -> bool | None:
    return run.captured_feature(key)


def configure_run_steering(run: ConversationRun, cfg: AgentConfig) -> None:
    """Attach in-run delivery when the run was accepted with it.

    A user's instruction needs the ``chat.steer`` setting and never reaches an independent
    job; an agent's input (``INBOX_DELIVERY``) reaches any standard root chat run.
    """
    from app.services.conversation_run_steers import CONVERSATION_STEERS

    if cfg.room_execution is not None:
        cfg.steer_store = None
        return
    steer, inbox = run_feature(run, CHAT_STEER), run_feature(run, INBOX_DELIVERY)
    if steer is None and inbox is None:
        return
    wanted = (steer is True and not cfg.independent_job) or inbox is True
    cfg.steer_store = (
        CONVERSATION_STEERS
        if wanted and cfg.run_path == "chat" and cfg.runtime_profile == "standard"
        else None
    )
