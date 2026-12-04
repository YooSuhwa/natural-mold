"""Audit action names from the accepted plan, section 14.1."""

from typing import Final

ORG_UPDATE: Final = "org.update"
ORG_CREATE: Final = "org.create"
ORG_ARCHIVE: Final = "org.archive"
ORG_RESTORE: Final = "org.restore"
TENANT_MEMBER_ADD: Final = "tenant.member_add"
TENANT_ROLE_GRANT: Final = "tenant.role_grant"
TENANT_ROLE_REVOKE: Final = "tenant.role_revoke"
TENANT_MEMBER_SUSPEND: Final = "tenant.member_suspend"
TENANT_MEMBER_REMOVE: Final = "tenant.member_remove"
TENANT_CREATE: Final = "tenant.create"
TENANT_UPDATE: Final = "tenant.update"
TENANT_SUSPEND: Final = "tenant.suspend"
TENANT_RESUME: Final = "tenant.resume"
TENANT_EXPORT: Final = "tenant.export"
TENANT_DELETION_SCHEDULE: Final = "tenant.deletion_schedule"
TENANT_DELETION_CANCEL: Final = "tenant.deletion_cancel"
TENANT_DELETED: Final = "tenant.deleted"
MARKETPLACE_SOURCE_REMOVED: Final = "marketplace.installation_source_removed"
TENANT_INVITATION_CREATE: Final = "tenant.invitation_create"
TENANT_INVITATION_ACCEPT: Final = "tenant.invitation_accept"
TENANT_INVITATION_REVOKE: Final = "tenant.invitation_revoke"
TENANT_INVITATION_RESEND: Final = "tenant.invitation_resend"
TENANT_INVITATION_REISSUE: Final = "tenant.invitation_reissue"
ORG_POLICY_UPDATE: Final = "org.policy_update"
ORG_CATALOG_POLICY_UPDATE: Final = "org.catalog_policy_update"
ORG_MEMBER_ADD: Final = "org.member_add"
ORG_MEMBER_REMOVE: Final = "org.member_remove"
ORG_MEMBER_SUSPEND: Final = "org.member_suspend"
ORG_ROLE_GRANT: Final = "org.role_grant"
ORG_ROLE_REVOKE: Final = "org.role_revoke"
ORG_CAPABILITY_GRANT: Final = "org.capability_grant"
ORG_CAPABILITY_REVOKE: Final = "org.capability_revoke"
ORG_INVITATION_CREATE: Final = "org.invitation_create"
ORG_INVITATION_ACCEPT: Final = "org.invitation_accept"
ORG_INVITATION_REVOKE: Final = "org.invitation_revoke"
GROUP_CREATE: Final = "group.create"
GROUP_UPDATE: Final = "group.update"
GROUP_DELETE: Final = "group.delete"
GROUP_MEMBER_ADD: Final = "group.member_add"
GROUP_MEMBER_REMOVE: Final = "group.member_remove"
AGENT_ARCHIVE: Final = "agent.archive"
AGENT_RESTORE: Final = "agent.restore"
AGENT_PURGE: Final = "agent.purge"
# E-06 (not in 14.1): accounts newly lent by a shared agent, confirmed on save (D17).
AGENT_DELEGATION_CONFIRM: Final = "agent.delegation_confirm"
GRANT_CREATE: Final = "grant.create"
GRANT_REVOKE: Final = "grant.revoke"
DELEGATION_CREATE: Final = "delegation.create"
DELEGATION_REVOKE: Final = "delegation.revoke"
DELEGATION_BROKEN: Final = "delegation.broken"  # F-03 validator (10.6)
DELEGATION_REATTACH: Final = "delegation.reattach"  # F-03: editor re-attaches (10.6)
# F-08 (14.1 "실행"): a non-interactive run refused at dispatch (reason_code = 11.6 reason).
RUN_BLOCKED: Final = "run.blocked"
GRANT_UPDATE: Final = "grant.update"
GRANT_EXPIRE: Final = "grant.expire"
# E-09 company publication (14.1 "정책·한도"); ``_cancel`` is the publisher's withdrawal.
POLICY_MARKETPLACE_PUBLISH_UPDATE: Final = "policy.marketplace_publish_update"
MARKETPLACE_TENANT_PUBLISH_REQUEST: Final = "marketplace.tenant_publish_request"
MARKETPLACE_TENANT_PUBLISH_APPROVE: Final = "marketplace.tenant_publish_approve"
MARKETPLACE_TENANT_PUBLISH_REJECT: Final = "marketplace.tenant_publish_reject"
MARKETPLACE_TENANT_PUBLISH_CANCEL: Final = "marketplace.tenant_publish_cancel"
OWNERSHIP_TRANSFER: Final = "ownership.transfer"
# E-07 company settings tier (14.1 "회사"): models and catalog policy share ``catalog_update``.
TENANT_CATALOG_UPDATE: Final = "tenant.catalog_update"
TENANT_CREDENTIAL_CREATE: Final = "tenant.credential_create"
TENANT_CREDENTIAL_UPDATE: Final = "tenant.credential_update"
TENANT_CREDENTIAL_DELETE: Final = "tenant.credential_delete"
TENANT_LLM_SETTINGS_UPDATE: Final = "tenant.llm_settings_update"
# E-08 retention (14.1 "정책·한도"): policy changes and what the daily sweep deleted.
POLICY_EXECUTION_UPDATE: Final = "policy.execution_update"
POLICY_RETENTION_UPDATE: Final = "policy.retention_update"
# Whether a request a model provider refused may be resent, and to which providers.
POLICY_MODEL_REFUSAL_RETRY_UPDATE: Final = "policy.model_refusal_retry_update"
# A company or organization turned a registered feature on or off (``app.feature_settings``).
FEATURE_SETTING_UPDATE: Final = "feature.setting_update"
CONVERSATION_GATE_POLICY_UPDATE: Final = "conversation_gate.policy_update"
# H-06 usage limits (14.1 "정책·한도"): any tier's limit or the member default changed.
POLICY_LIMITS_UPDATE: Final = "policy.limits_update"
RETENTION_PURGE: Final = "retention.purge"
# F-04 per-user connections (14.1 "자격 증명 연결"); the mode switch is not in 14.1.
CREDENTIAL_BINDING_CREATE: Final = "credential_binding.create"
CREDENTIAL_BINDING_DELETE: Final = "credential_binding.delete"
CREDENTIAL_MODE_UPDATE: Final = "credential_mode.update"
# F-09 shared operating memo (11.8): editor writes and proposal decisions.
AGENT_MEMO_UPDATE: Final = "agent_memo.update"
AGENT_MEMO_PROPOSAL_DECIDE: Final = "agent_memo.proposal_decide"
# F-09: a non-owner editor changed the agent memory settings (owner changes: unchanged).
AGENT_MEMORY_SETTINGS_UPDATE: Final = "agent.memory_settings_update"
# Personal memory (memory policy plan 15, 5.7): records and proposals. Metadata carries ids,
# scope, length and the write channel only, never the memory text.
MEMORY_RECORD_CREATE: Final = "memory.record_create"
MEMORY_RECORD_UPDATE: Final = "memory.record_update"
MEMORY_RECORD_DELETE: Final = "memory.record_delete"
MEMORY_RECORD_DELETE_BULK: Final = "memory.record_delete_bulk"
MEMORY_RECORD_REVOKE: Final = "memory.record_revoke"
MEMORY_RECORD_RESTORE: Final = "memory.record_restore"
MEMORY_EXPORT: Final = "memory.export"
MEMORY_PROPOSAL_CREATE: Final = "memory.proposal_create"
MEMORY_PROPOSAL_APPROVE: Final = "memory.proposal_approve"
MEMORY_PROPOSAL_REJECT: Final = "memory.proposal_reject"
# Plan 15 (5.12): "내 프로필"/"작업 메모" edits, and a memory pinned to or taken off one.
MEMORY_PROFILE_UPDATE: Final = "memory.profile_update"
MEMORY_RECORD_PIN: Final = "memory.record_pin"
MEMORY_RECORD_UNPIN: Final = "memory.record_unpin"
# Q14: a company's memory vector model chosen, changed or turned off (no memory text).
MEMORY_VECTOR_MODEL_UPDATE: Final = "memory.vector_model_update"
# 5.6: one consolidation run (counts only); Q9: the company memory policy changed.
MEMORY_CONSOLIDATION_RUN: Final = "memory.consolidation_run"
MEMORY_TENANT_POLICY_UPDATE: Final = "memory.tenant_policy_update"
ROOM_CREATE: Final = "room.create"
ROOM_UPDATE: Final = "room.update"
ROOM_INSTRUCTIONS_UPDATE: Final = "room.instructions_update"
ROOM_ARCHIVE: Final = "room.archive"
ROOM_RESTORE: Final = "room.restore"
ROOM_DELETE: Final = "room.delete"
ROOM_AGENT_INVITE: Final = "room.agent_invite"
ROOM_AGENT_ROLE_CHANGE: Final = "room.agent_role_change"
ROOM_AGENT_REMOVE: Final = "room.agent_remove"
ROOM_MEMBER_ADD: Final = "room.member_add"
ROOM_MEMBER_REMOVE: Final = "room.member_remove"
ROOM_MEMBER_ROLE_CHANGE: Final = "room.member_role_change"
ROOM_MEMBER_EXPIRE: Final = "room.member_expire"
ROOM_MEMBER_EXPIRY_CHANGE: Final = "room.member_expiry_change"
ROOM_OWNERSHIP_TRANSFER: Final = "room.ownership_transfer"
# 순번 23 workflows (workflow-plan 3.6): created, a version published, archived.
WORKFLOW_CREATE: Final = "workflow.create"
WORKFLOW_PUBLISH: Final = "workflow.publish"
WORKFLOW_ARCHIVE: Final = "workflow.archive"
# W2a runs: started by the runner, finished (outcome and reason), canceled.
WORKFLOW_RUN_START: Final = "workflow.run_start"
WORKFLOW_RUN_FINISH: Final = "workflow.run_finish"
WORKFLOW_RUN_CANCEL: Final = "workflow.run_cancel"
# W4: an agent step stopped with no stored result (3.5); the runner is asked to check it.
WORKFLOW_STEP_UNKNOWN: Final = "workflow.step_unknown"
# Loops (workflow-loop-plan 3.3): a loop hit its round limit (or the usage limit) and took
# its ``limit`` exit. Once per loop exit, not per round.
WORKFLOW_LOOP_LIMIT: Final = "workflow.loop_limit"
# H-01 access requests (14.1 "요청"); expiry is a status change, not an audit action.
ACCESS_REQUEST_CREATE: Final = "access_request.create"
ACCESS_REQUEST_APPROVE: Final = "access_request.approve"
ACCESS_REQUEST_DENY: Final = "access_request.deny"
ACCESS_REQUEST_CANCEL: Final = "access_request.cancel"
# H-08 company SSO (10.10, S30): domains, connections, policy and SSO/break-glass logins.
AUTH_LOGIN: Final = "auth.login"
AUTH_SSO_LOGIN: Final = "auth.sso_login"
AUTH_SSO_BREAK_GLASS_LOGIN: Final = "auth.sso_break_glass_login"
TENANT_SSO_DOMAIN_ADD: Final = "tenant.sso_domain_add"
TENANT_SSO_DOMAIN_VERIFY: Final = "tenant.sso_domain_verify"
TENANT_SSO_DOMAIN_REMOVE: Final = "tenant.sso_domain_remove"
TENANT_SSO_CONNECTION_CREATE: Final = "tenant.sso_connection_create"
TENANT_SSO_CONNECTION_UPDATE: Final = "tenant.sso_connection_update"
TENANT_SSO_CONNECTION_DELETE: Final = "tenant.sso_connection_delete"
TENANT_SSO_CONNECTION_TEST: Final = "tenant.sso_connection_test"
TENANT_SSO_CONNECTION_ACTIVATE: Final = "tenant.sso_connection_activate"
TENANT_SSO_POLICY_UPDATE: Final = "tenant.sso_policy_update"
AUTH_SSO_LINK: Final = "auth.sso_link"
# H-04 operator sync screen (14.3, S27): platform events, no company scope.
AUTHZ_RECONCILE_RUN: Final = "authz.reconcile_run"
AUTHZ_OUTBOX_RETRY: Final = "authz.outbox_retry"
# Approval inbox (feature plan v2 순번 13, 17.2): a request made, decided once, expired.
APPROVAL_REQUESTED: Final = "approval.requested"
APPROVAL_DECIDED: Final = "approval.decided"
APPROVAL_EXPIRED: Final = "approval.expired"
# Tool approval modes (approval-modes-plan 3.6): a risky call that ran without asking, a
# conversation grant made or revoked, an agent's settings changed.
APPROVAL_AUTO_ALLOWED: Final = "approval.auto_allowed"
APPROVAL_GRANT_CREATED: Final = "approval.grant_created"
APPROVAL_GRANT_REVOKED: Final = "approval.grant_revoked"
AGENT_TOOL_APPROVAL_UPDATED: Final = "agent.tool_approval_updated"
# Tool governance (tool-governance-plan 3.3): a tool's or MCP server's own default changed.
TOOL_APPROVAL_DEFAULT_UPDATED: Final = "tool.approval_default_updated"
# The company's policy for one tool or MCP server changed (plan 3.4, 3.10).
RESOURCE_POLICY_UPDATED: Final = "resource_policy.updated"
# Who may register tools, MCP servers, skills and agents changed (plan 3.6, 3.10).
REGISTRATION_SETTINGS_UPDATED: Final = "registration.settings_updated"
# Registration review (plan 3.7, 3.10): sent to an administrator, decided, sent back.
REGISTRATION_REQUESTED: Final = "registration.requested"
REGISTRATION_APPROVED: Final = "registration.approved"
REGISTRATION_REJECTED: Final = "registration.rejected"
REGISTRATION_RESET: Final = "registration.reset"
# One tool of a server blocked for named people or teams (plan 3.6).
MCP_TOOL_BLOCK_UPDATED: Final = "mcp_tool.block_updated"
# Emergency stop (순번 13, 17.4): applied to an agent, a person's agents or an MCP server.
EMERGENCY_STOP_APPLY: Final = "emergency_stop.apply"
EMERGENCY_STOP_RELEASE: Final = "emergency_stop.release"
