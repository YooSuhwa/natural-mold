"""m92 (I-06): reviewed physical-table inventory for company row-level security.

Every physical table must be classified before m92 installs a policy, so a new
table without a reviewed company boundary aborts the migration instead of
silently staying readable across companies (plan 8.8, D24).

* ``DIRECT_TENANT``: the row carries ``tenant_id`` (``PLATFORM_CATALOG`` rows
  may have ``tenant_id IS NULL`` = platform catalog, readable by every company).
* ``CHILDREN`` (``rls_children``): the company comes from protected parents.
* ``GLOBAL_IDENTITY`` / ``GLOBAL_SELF``: cross-company identity rows.
* ``PLATFORM_ONLY``: instance infrastructure, platform scope only.
* ``RUNTIME_EXEMPT``: tables written by separate connections outside Moldy's
  scoped sessions (LangGraph checkpointer, APScheduler job store, Alembic).
  Plan 8.8: the checkpointer pool is outside RLS; its tenant boundary is the
  conversation gate plus the checkpoint metadata cross-check.
"""

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Final

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.migrations.org_authz_v1.rls_children import CHILDREN, LEGACY_OAUTH

ACCOUNTING_READ_TABLES: Final = frozenset(
    {"execution_reservations", "execution_reservation_scopes", "execution_charge_links"}
)

SKILL_PLAN_TABLES: Final = frozenset(
    {
        "agent_approval_overrides",
        "skill_execution_plans",
        "skill_plan_runs",
        "skill_policy_snapshots",
        "skill_image_batches",
        "skill_image_items",
        "skill_approval_actions",
        "skill_cost_reservations",
    }
)
SEPARATE_READ_TABLES: Final = ACCOUNTING_READ_TABLES | {
    "skill_catalog_verdicts",
    "skill_execution_profiles",
}

DIRECT_TENANT: Final = frozenset(
    {
        "moldy_access_inputs",
        "moldy_access_preferences",
        "moldy_access_sessions",
        "moldy_private_drafts",
        "moldy_confirmations",
        "moldy_context_summaries",
        "moldy_contexts",
        "moldy_decisions",
        "moldy_deliveries",
        "moldy_outbox",
        "moldy_private_sessions",
        "private_text_slots",
        "moldy_profiles",
        "moldy_requests",
        "moldy_search_items",
        "moldy_steps",
        "moldy_work",
        "team_settings",
        "team_sessions",
        "team_tasks",
        "team_messages",
        "team_deliveries",
        "team_invocations",
        "team_invocation_attempts",
        *SKILL_PLAN_TABLES,
        "execution_attempts",
        "execution_budget_periods",
        "execution_charge_links",
        "execution_company_charges",
        "execution_continuations",
        "execution_effects",
        "execution_participants",
        "execution_requests",
        "skill_intakes",
        "skill_inspections",
        "skill_installations",
        "skill_evaluation_trials",
        "skill_evaluation_cleanups",
        "execution_reservation_scopes",
        "execution_reservations",
        "access_requests",
        "ag_ui_command_receipts",
        "web_change_receipts",
        "agent_api_keys",
        "agent_api_runs",
        "agent_blueprints",
        "agent_deployments",
        "agent_guardrail_bindings",
        "agent_purge_receipts",
        "agent_trigger_runs",
        "agent_triggers",
        "agents",
        "approval_grants",
        "approval_requests",
        "audit_events",
        "authz_revocations",
        "builder_sessions",
        "chat_notification_outbox",
        "conversation_artifacts",
        "conversation_goals",
        "conversation_run_steers",
        "conversation_run_tool_receipts",
        "conversation_runs",
        "conversations",
        "credential_defaults",
        "credentials",
        "daily_spend_agent",
        "daily_spend_model",
        "daily_spend_user",
        "spend_events",
        "emergency_stops",
        "goal_sandboxes",
        "group_members",
        "groups",
        "gate_feedback",
        "guardrail_events",
        "guardrail_pseudonyms",
        "guardrail_template_versions",
        "guardrail_templates",
        "independent_chat_jobs",
        "jobs",
        "marketplace_installations",
        "marketplace_items",
        "mcp_servers",
        "llm_routes",
        "memory_consolidation_runs",
        "memory_embeddings",
        "memory_erasures",
        "memory_profile_docs",
        "memory_proposals",
        "memory_recall_runs",
        "memory_recalls",
        "memory_records",
        "memory_revisions",
        "memory_sources",
        "message_attachments",
        "models",
        "notifications",
        "org_capability_grants",
        "org_invitations",
        "organization_members",
        "organization_role_grants",
        "organizations",
        "connection_profiles",
        "resource_credential_bindings",
        "resource_grants",
        "research_search_usage",
        "research_runs",
        "research_attempts",
        "installation_plans",
        "installation_dependencies",
        "skill_tool_requirements",
        "research_probes",
        "tool_request_plans",
        "resource_policies",
        "tool_call_windows",
        "rooms",
        "room_agents",
        "room_assignment_runs",
        "room_assignment_status_outbox",
        "room_assignments",
        "room_assignment_results",
        "room_command_receipts",
        "room_deliveries",
        "room_events",
        "room_execution_bindings",
        "room_file_versions",
        "room_file_objects",
        "room_file_candidates",
        "room_file_publications",
        "room_message_files",
        "room_message_file_outputs",
        "room_instruction_versions",
        "room_instruction_files",
        "room_member_periods",
        "room_message_versions",
        "room_messages",
        "room_automations",
        "room_automation_events",
        "room_peer_delegations",
        "room_progress_sources",
        "room_read_positions",
        "room_question_waits",
        "room_requests",
        "room_router_calls",
        "room_supplements",
        "room_tasks",
        "room_work_commands",
        "share_links",
        "skill_builder_sessions",
        "skills",
        "sso_connections",
        "system_llm_settings",
        "tenant_domains",
        "tenant_exports",
        "tenant_invitations",
        "tenant_members",
        "tenant_purges",
        "tenant_role_grants",
        "token_usages",
        "tool_connection_wait_credentials",
        "tool_connection_waits",
        "tools",
        "workflow_runs",
        "workflow_schedules",
        "workflow_step_runs",
        "workflow_versions",
        "workflow_webhooks",
        "workflows",
    }
)
PLATFORM_CATALOG: Final = frozenset(
    {
        "credentials",
        "marketplace_items",
        "mcp_servers",
        "models",
        "skills",
        "system_llm_settings",
        "tools",
    }
)
PLATFORM_ONLY: Final = frozenset(
    {
        "authz_model_versions",
        "authz_outbox",
        "authz_reconcile_runs",
        "authz_shadow_diffs",
        "guardrail_model_settings",
        "account_mail_settings",
        "account_mail_outbox",
        "account_signup_challenges",
        "account_mail_limits",
        "job_workers",
        "llm_route_health",
        "platform_skill_inspections",
        "skill_github_request_window",
        "_m11_dedup_connection_snapshot",
        "_m11_dedup_tool_remap",
        "_m11_tool_backfill_provenance",
        "_m9_migrated_connections",
        "agent_creation_sessions",
    }
)
GLOBAL_IDENTITY: Final = frozenset({"login_sessions", "refresh_tokens", "user_identities", "users"})
IDENTITY_DIRECTORY: Final = frozenset(
    {
        "audit_events",
        "group_members",
        "groups",
        "org_invitations",
        "organization_members",
        "organization_role_grants",
        "organizations",
        "sso_connections",
        "tenant_domains",
        "tenant_invitations",
        "tenant_members",
        "tenant_role_grants",
        "tenants",
    }
)
GLOBAL_SELF: Final = frozenset({"user_memory_settings"})
RUNTIME_EXEMPT: Final = frozenset(
    {
        "alembic_version",
        "apscheduler_jobs",
        "checkpoint_blobs",
        "checkpoint_migrations",
        "checkpoint_writes",
        "checkpoints",
    }
)


class SpecialTable(StrEnum):
    SKILL_PROFILES = "skill_execution_profiles"
    SKILL_VERDICTS = "skill_catalog_verdicts"
    TENANTS = "tenants"
    TEMPLATES = "templates"
    HEALTH_HISTORY = "health_check_history"
    SKILL_USAGE = "skill_usage_events"


SPECIAL: Final = frozenset(SpecialTable)
CATEGORIES: Final = (
    DIRECT_TENANT,
    PLATFORM_ONLY,
    GLOBAL_IDENTITY,
    GLOBAL_SELF,
    RUNTIME_EXEMPT,
    SPECIAL,
    frozenset(CHILDREN),
)
CLASSIFIED: Final = frozenset().union(*CATEGORIES)


class RlsInventoryError(RuntimeError):
    def __init__(self, tables: tuple[str, ...]) -> None:
        self.tables = tables
        super().__init__("Unclassified or invalid RLS tables: " + ", ".join(tables))


def inventory_problems(names: Iterable[str], columns: Mapping[str, Iterable[str]]) -> list[str]:
    """Unclassified tables and broken shapes; empty means m92 may install policies."""
    present = set(names)
    problems = sorted(present - CLASSIFIED)
    if sum(map(len, CATEGORIES)) != len(CLASSIFIED):
        problems.append("duplicate classification")
    for name in sorted(present & DIRECT_TENANT):
        if "tenant_id" not in set(columns.get(name, ())):
            problems.append(name + ".tenant_id")
    for name in sorted(present & CHILDREN.keys()):
        local = set(columns.get(name, ()))
        rule = CHILDREN[name]
        if (
            name == "credential_oauth_states"
            and "connection_profiles" not in present
            and "profile_id" not in local
        ):
            rule = LEGACY_OAUTH
        for parent in rule.parents:
            if parent.local_column not in local or parent.table not in present:
                problems.append(name + "." + parent.local_column)
    return problems


def protected_tables(names: Iterable[str]) -> tuple[str, ...]:
    """Physical tables that receive the ``tenant_boundary`` policy (all but exempt)."""
    return tuple(sorted(set(names) - RUNTIME_EXEMPT))


def classified_tables(connection: Connection) -> tuple[str, ...]:
    """Inspect the live schema and fail before any DDL when it is not fully reviewed."""
    inspector = sa.inspect(connection)
    names = inspector.get_table_names()
    columns = {name: [c["name"] for c in inspector.get_columns(name)] for name in names}
    problems = inventory_problems(names, columns)
    if problems:
        raise RlsInventoryError(tuple(problems))
    return protected_tables(names)
