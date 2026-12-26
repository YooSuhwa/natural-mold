export type UsageTargetKind = 'user' | 'agent' | 'model'

export type UsageGroupBy = 'date' | 'target'

export interface UsageDailyEntry {
  date: string | null
  target_id: string | null
  target_label: string | null
  total_tokens_in: number
  total_tokens_out: number
  total_cost_usd: number
  request_count: number
}

export interface UsageDailyParams {
  target_kind: UsageTargetKind
  target_id?: string
  from?: string
  to?: string
  group_by: UsageGroupBy
}

export type UsageMetric = 'cost' | 'tokens' | 'requests'

export type BudgetReason = 'week' | 'month' | 'shared' | 'agent'
export interface BudgetRecovery {
  blocking_reasons: BudgetReason[]
  recovery: 'none' | 'reset' | 'policy_change'
  retry_at: string | null
}
export interface MemberBudgetPeriod {
  period: 'week' | 'month'
  source: 'member' | 'org_default'
  limit: string
  used: string
  held?: string
  remaining: string
  starts_at: string
  resets_at: string
}
export interface MyUsageBudget extends BudgetRecovery {
  org_id: string
  available_amount: string | null
  available_reason: BudgetReason | null
  is_blocked: boolean
  periods: MemberBudgetPeriod[]
  month_totals: {
    starts_at: string
    resets_at: string
    cost_usd: string
    total_tokens: number
    request_count: number
  }
}
