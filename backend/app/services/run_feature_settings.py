"""Run-local feature settings captured from the already-locked company and organization."""

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import ExecutionTransactionProof
from app.feature_settings import CHAT_STEER, decide, stored_values
from app.models.conversation_run import ConversationRun
from app.services.tenants.prompt_cache import selected_orgs

FEATURE_SNAPSHOT = "feature_settings"
PROMPT_CACHE = "models.openai_prompt_cache"


def capture_run_features(proof: ExecutionTransactionProof, context: OrgContext) -> dict[str, bool]:
    tenant = proof.cursor.held_row(LockClass.TENANT, context.tenant_id)
    organization = proof.cursor.held_row(LockClass.ORGANIZATION, context.org_id)
    stored = stored_values(tenant.settings, organization.settings)
    return {
        CHAT_STEER: decide(CHAT_STEER, stored).value is True,
        PROMPT_CACHE: context.org_id in selected_orgs(tenant.settings or {}),
    }


def run_feature(run: ConversationRun, key: str) -> bool | None:
    captured = (run.metadata_json or {}).get(FEATURE_SNAPSHOT)
    value = captured.get(key) if isinstance(captured, dict) else None
    return value if isinstance(value, bool) else None


def configure_run_steering(run: ConversationRun, cfg: AgentConfig) -> None:
    from app.services.conversation_run_steers import CONVERSATION_STEERS

    captured = run_feature(run, CHAT_STEER)
    if captured is not None:
        cfg.steer_store = (
            CONVERSATION_STEERS
            if captured
            and cfg.run_path == "chat"
            and not cfg.independent_job
            and cfg.runtime_profile == "standard"
            else None
        )
