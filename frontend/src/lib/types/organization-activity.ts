export type ActivityRange = { from: string; to: string }
export type ActivityGrouping = 'purpose' | 'model' | 'day'

export interface ActivityScope {
  orgId: string
  userId: string
  range: ActivityRange
}

interface CallUsage {
  key: string
  calls: number
  sends: number
  failed: number
  cost_usd: number
  unknown_cost_calls: number
  cache_read_tokens: number
  p50_ms: number | null
  p95_ms: number | null
}

interface SendAttempt {
  run_id: string | null
  purpose: string
  model: string | null
  transport: string | null
  status: string
  error_kind: string | null
  http_status: number | null
  provider_request_id: string | null
  first_token_ms: number | null
  cost_source: string | null
}

interface ToolUsage {
  resource_key: string | null
  name: string
  calls: number
  success: number
  refused: number
  unknown: number
  p50_ms: number | null
}

interface ApprovalUsage {
  risk_tier: number
  asked: number
  approved: number
  rejected: number
  expired: number
  p50_seconds: number | null
}

export interface ActivityPages {
  calls: { items: CallUsage[]; total_cost_usd: number }
  attempts: { items: SendAttempt[]; next_cursor: string | null }
  tools: { items: ToolUsage[] }
  approvals: { items: ApprovalUsage[] }
}
