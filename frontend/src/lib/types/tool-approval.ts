import type { ToolApprovalPath, ToolApprovalPolicyV1, ToolApprovalRule } from './runtime-policy'

export type ToolApprovalKind = 'ask' | 'auto' | 'when' | 'hidden' | 'refused'
export type ToolApprovalDelivery = 'card' | 'wait' | 'per_schedule' | 'per_deployment'

export interface ToolApprovalCell {
  path: ToolApprovalPath
  kind: ToolApprovalKind
  layer: string
  reason: string
  delivery: ToolApprovalDelivery
  rule: ToolApprovalRule | null
  only_changes?: boolean
}

export interface ToolApprovalTool {
  key: string
  name: string
  label?: string | null
  source?: string | null
  level: string
  available?: boolean
  restriction?: 'company' | 'runtime' | null
  locked: boolean
  grantable: boolean
  allowed_modes?: ('always' | 'when' | 'never')[] | null
  cells: ToolApprovalCell[]
}

export interface ToolApprovalPart {
  key: string
  name: string
  kind: 'skill' | 'agent'
  level: string | null
  available?: boolean
  restriction?: 'company' | 'runtime' | null
  locked: boolean
  allowed_modes?: ('always' | 'when' | 'never')[] | null
  cells: ToolApprovalCell[]
}

export interface ToolApprovalView {
  revision: number
  source: 'stored' | 'legacy_compat'
  settings: ToolApprovalPolicyV1 | null
  unresolved?: string[]
  company_actions: Record<string, string>
  company_always_ask: string[]
  tools: ToolApprovalTool[]
  parts?: ToolApprovalPart[]
}

export interface ToolGrant {
  id: string
  tool_name: string
  created_at: string
}
