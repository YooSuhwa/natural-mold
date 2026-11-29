"""Stable identifiers for leader-owned APScheduler maintenance jobs."""

from enum import StrEnum


class LeaderSchedulerJobId(StrEnum):
    CREDENTIAL_ROTATION = "credential_rotation"
    CATALOG_UPDATE = "catalog_update"
    CATALOG_BOOTSTRAP = "catalog_update_bootstrap"
    HEALTH_CHECK = "health_check_sweep"
    REFRESH_TOKEN_GC = "refresh_token_gc"  # noqa: S105 - stable scheduler job id
    DRAFT_CONVERSATION_GC = "draft_conversation_gc"
    SKILL_DRAFT_GC = "skill_draft_workspace_gc"
    ORPHAN_ATTACHMENT_GC = "orphan_attachment_gc"
    MCP_HEALTH = "mcp_health_poll"
    CONVERSATION_QUEUE_RECOVERY = "conversation_queue_recovery"
    CONVERSATION_RUN_STALE_SWEEP = "conversation_run_stale_sweep"
    CHAT_RUN_RECOVERY_SWEEP = "chat_run_recovery_sweep"
    GOAL_SANDBOX_MAINTENANCE = "goal_sandbox_maintenance"
    SKILL_RUNTIME_CLEANUP = "skill_runtime_cleanup"
    BROKER_EVICTION = "broker_eviction"
    AUTHZ_OUTBOX_DRAIN = "authz_outbox_drain"
    AUTHZ_RECONCILE = "authz_reconcile"
    AUTHZ_EXPIRY = "authz_expiry_cleanup"
    AUTHZ_ALERT = "authz_backlog_alert"
    AUTHZ_DELEGATION_VALIDATE = "authz_delegation_validate"
    CHAT_ARCHIVE_EXPIRY = "chat_archive_expiry"
    RETENTION_SWEEP = "retention_sweep"
    TENANT_PURGE = "tenant_purge"
    TENANT_EXPORT_GC = "tenant_export_gc"
    APPROVAL_SWEEP = "approval_sweep"
    CHAT_NOTIFICATION_DRAIN = "chat_notification_drain"
    WORKFLOW_CHAT_RESUME = "workflow_chat_resume"
    WORKFLOW_SCHEDULES = "workflow_schedules"
