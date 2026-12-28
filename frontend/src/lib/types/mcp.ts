import type { ToolTier } from './guardrails'
import type { CredentialMode } from './readiness'
import type { RegistrationState } from './approval'
import type { ToolApprovalToolV1 } from './runtime-policy'

export type McpTransport = 'stdio' | 'sse' | 'streamable_http'
export type McpStatus =
  | 'unknown'
  | 'connected'
  | 'auth_needed'
  | 'unreachable'
  | 'timeout'
  | 'disabled'

export interface McpServer {
  id: string
  user_id: string
  name: string
  description: string | null
  transport: McpTransport | string
  url: string | null
  command: string | null
  args: unknown[]
  env_vars: Record<string, unknown>
  headers: Record<string, unknown>
  credential_id: string | null
  credential_mode?: CredentialMode
  credential_definition_key?: string | null
  status: McpStatus | string
  last_pinged_at: string | null
  last_tool_count: number | null
  last_error: string | null
  is_system: boolean
  health_status: string | null
  health_polled_at: string | null
  health_message: string | null
  approval_default?: ToolApprovalToolV1 | null
  call_timeout_seconds?: number | null
  registration_state?: RegistrationState
  created_at: string
  updated_at: string
}

export interface McpToolBlock {
  grant_id: string
  principal_type: 'user' | 'group'
  principal_id: string
  display_name: string | null
  member_count: number | null
  granted_by: string | null
  granted_at: string
}

export interface McpToolPendingVersion {
  description: string
  input_schema: Record<string, unknown>
  annotations: Record<string, unknown>
  metadata: Record<string, unknown>
  fingerprint: string
}

export type McpToolReviewState = 'pending' | 'approved' | 'rejected'

export type McpToolReviewDecision = 'approve' | 'reject'

export interface McpTool extends ToolTier {
  id: string
  server_id: string
  name: string
  description: string | null
  input_schema: Record<string, unknown>
  enabled: boolean
  review_state: McpToolReviewState
  pending_version: McpToolPendingVersion | null
  reviewed_at: string | null
  approval_default?: ToolApprovalToolV1 | null
  last_seen_at: string | null
  created_at: string
  updated_at: string
}

export interface McpServerDetail extends McpServer {
  tools: McpTool[]
}

export interface McpServerCreateRequest {
  name: string
  description?: string | null
  transport: McpTransport
  url?: string | null
  command?: string | null
  args?: unknown[]
  env_vars?: Record<string, unknown>
  headers?: Record<string, unknown>
  credential_id?: string | null
}

export interface McpServerUpdateRequest {
  name?: string
  description?: string | null
  transport?: McpTransport
  url?: string | null
  command?: string | null
  args?: unknown[]
  env_vars?: Record<string, unknown>
  headers?: Record<string, unknown>
  credential_id?: string | null
  call_timeout_seconds?: number | null
  status?: McpStatus
}

export interface McpTestResult {
  success: boolean
  status: string
  server_info: Record<string, unknown>
  tool_count: number
  error: string | null
  auth_status?: string | null
}

export interface McpDiscoverResult {
  success: boolean
  status: string
  tools: McpTool[]
  error: string | null
  auth_status?: string | null
}

export interface McpProbeRequest {
  transport?: McpTransport
  url?: string | null
  command?: string | null
  headers?: Record<string, unknown>
  credential_id?: string | null
  registry_key?: string | null
}

export interface McpProbeTool {
  name: string
  description: string | null
  input_schema: Record<string, unknown>
}

export interface McpProbeResult {
  success: boolean
  server_info: Record<string, unknown>
  tools: McpProbeTool[]
  error: string | null
  status?: string | null
}

export interface McpToolWithServer extends Pick<
  ToolTier,
  'base_tier' | 'effective_tier' | 'tool_fingerprint'
> {
  id: string
  name: string
  description: string | null
  enabled: boolean
  server_id: string
  server_name: string
}

export interface McpServerWizardData {
  name: string
  description: string
  transport: McpTransport
  url: string
  command: string
  args: string[]
  credential_id: string | null
  env_vars: Record<string, string>
  headers: Record<string, string>
}

export interface McpRegistryEntry {
  key: string
  display_name: string
  description: string | null
  icon_id: string | null
  transport: McpTransport
  url: string | null
  command: string | null
  args: string[] | null
  env_vars: Record<string, string>
  credential_definition_key: string | null
  documentation_url: string | null
}

export interface McpFromRegistryRequest {
  registry_key: string
  name: string
  credential_id?: string | null
}

export interface McpImportEntry {
  transport?: McpTransport
  command?: string
  args?: string[]
  env?: Record<string, string>
  url?: string
  headers?: Record<string, string>
  credential_id?: string | null
  description?: string | null
  call_timeout_seconds?: number | null
}

export interface McpImportRequest {
  mcpServers: Record<string, McpImportEntry>
  overwrite?: boolean
}

export interface McpImportError {
  name: string
  reason: string
}

export interface McpImportResult {
  created: number
  updated: number
  skipped: number
  errors: McpImportError[]
}

export interface McpExportResponse {
  mcpServers: Record<string, McpImportEntry>
}
