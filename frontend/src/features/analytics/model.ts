import { formatDisplayNumber } from '@/lib/utils/display-format'

export const tabs = ['overview', 'agents', 'people', 'cost'] as const
export type Tab = (typeof tabs)[number]
export const periods = ['7d', '30d', '90d'] as const
export const sortNames = {
  name: 'name',
  n: 'started',
  bad: 'failed',
  sr: 'success',
  p95: 'p95',
  cost: 'linked',
  recent: 'recent',
} as const
export const states = [
  'completed',
  'failed',
  'interrupted',
  'canceled',
  'running',
  'canceling',
  'stale',
] as const
type State = (typeof states)[number]
type Failure =
  | 'provider_timeout'
  | 'provider_budget_exceeded'
  | 'llm_credential_required'
  | 'model_refused'
  | 'output_truncated'
  | 'repeated_steps'
  | 'runtime_error'
  | 'worker_lost'
  | 'stream_error'
  | 'other'
type Sample = { sample_count: number; missing_count: number; p50: number | null }
export type Metrics = {
  started: number
  outcomes: Record<State, number>
  pending_approval_within_interrupted: number
  success: { value: number | null; numerator: number; denominator: number }
  latency_ms: Sample & { p95: number | null }
  ttft_ms: Sample
}
export type Day = Metrics & {
  day: string
  coverage: 'ready' | 'partial' | 'empty' | 'not_collected'
}
type Name = { id: string; name: string }
export type Budget = {
  used: string
  limit: string | null
  ratio: number | null
  exceeded: boolean
  resets_at: string
  period: string
}
export type Org = Name & Evidence & { budget: Budget }
type Agent = Name &
  Metrics & {
    trend: { day: string; started: number | null }[]
    org_id: string
    organization: string
    cost: string | null
    recent: string | null
  }
type Attention<T> = { count: number; first: T | null }
export type Evidence = {
  pending: number
  missing_count: number
  adjustments: number
  status: 'partial' | 'ready'
  amount: string | null
}
export type Billing = Evidence & {
  company_only: string | null
  unassigned: string
  budget: Budget | null
}
type Common = {
  as_of: string
  window: { period: string; timezone: string; from: string; to_exclusive: string }
  scope: { kind: 'agent' | 'self' | 'org' | 'tenant'; org_id: string | null; tenant_id: string }
  organizations: Name[]
  can_edit: boolean
  can_tenant: boolean
  next_cursor: string | null
}
export type Summary = Metrics & {
  collected_from: string | null
  daily: Day[]
  previous: Metrics
  previous_daily: Day[]
}
export type Overview = Summary & {
  active: number
  eligible: number
  billing: Billing
  fail_attention: Attention<Agent>
  limit_attention: Attention<Org>
}
export type Performance = Summary & {
  agent: Name & { organization: string }
  can_list: boolean
  has_history: boolean
  failures: { count: number; code: Failure; share: number }[]
  unavailable: ('timing' | 'settled')[]
  settled: null | {
    previous_daily: Record<string, string>
    amount: string | null
    daily: Record<string, string>
    pending: number
    missing_count: number
    legacy: number
    adjustments: number
  }
}
export type Results = {
  overview: Overview
  agents: { items: Agent[]; total: number }
  people: { items: (Org & Metrics)[] }
  cost: { items: Org[]; billing: Billing }
  performance: Performance
}
export type Report = { [K in keyof Results]: Common & Results[K] & { tab: K } }[keyof Results]
export type RunPage = {
  next_cursor: string | null
  items: {
    conversation_id?: string
    can_trace?: boolean
    started_at: string
    status: State
    error_code: Failure | null
    elapsed_ms: number | null
  }[]
}
export type Drill = { day?: string; error_code?: Failure; status?: State }
export type Navigate = (patch: Record<string, string | undefined>, reset?: boolean) => void

export function requestPath(tab: keyof Results, query: string, agentId?: string) {
  const params = new URLSearchParams(query)
  const fields = new Set(['scope', 'period', 'path', 'as_of', 'org_id'])
  if (!agentId) fields.add('tab')
  if (tab === 'agents')
    for (const field of ['sort', 'order', 'limit', 'cursor', 'attention']) fields.add(field)
  if (tab === 'cost') fields.add('attention')
  for (const [key, value] of params) {
    if (!fields.delete(key) || !value) return null
    if (key === 'tab' && value !== tab) return null
    if (key === 'period' && !periods.some((p) => p === value)) return null
    if (key === 'scope' && !['self', 'agent', 'org', 'tenant'].includes(value)) return null
    if (key === 'path' && value !== 'web_chat') return null
    if (key === 'attention' && value !== (tab === 'agents' ? 'fail' : 'limit')) return null
    if (key === 'sort' && !Object.hasOwn(sortNames, value)) return null
    if (key === 'order' && !['asc', 'desc'].includes(value)) return null
    if (key === 'limit' && !/^(?:[1-9][0-9]?|100)$/.test(value)) return null
    if (key === 'org_id' && !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)) return null
    if (key === 'as_of' && !Number.isFinite(Date.parse(value))) return null
    if (key === 'cursor' && !/^[A-Za-z0-9_.-]{1,1024}$/.test(value)) return null
  }
  params.delete('tab')
  const endpoint = agentId
    ? `agents/${encodeURIComponent(agentId)}/performance`
    : tab === 'people'
      ? 'organizations'
      : tab === 'cost'
        ? 'costs'
        : tab
  return `/api/analytics/v1/${endpoint}?${params}`
}

export function updateFilters(
  input: string,
  patch: Record<string, string | undefined>,
  reset = false,
) {
  const current = new URLSearchParams(input)
  const next = new URLSearchParams()
  for (const key of [
    'scope',
    'org_id',
    'period',
    'tab',
    'as_of',
    'sort',
    'order',
    'attention',
    'limit',
  ]) {
    if (reset && !['scope', 'org_id', 'period', 'tab'].includes(key)) continue
    const value = current.get(key)
    if (value) next.set(key, value)
  }
  for (const [key, value] of Object.entries(patch)) {
    if (value) next.set(key, value)
    else next.delete(key)
  }
  return next.toString()
}
export function percent(rate: number | null) {
  return formatDisplayNumber(rate, {
    style: 'percent',
    maximumFractionDigits: 1,
    useGrouping: false,
    fallback: '—',
  })
}
export function usd(value: string | null | undefined) {
  if (value == null) return '—'
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 8,
  }).format(Number(value))
}
export function ms(value: number | null) {
  return value === null ? '—' : `${Math.round(value)} ms`
}

export function chartPage(count: number, selected: number, width: number) {
  const capacity = Math.max(1, Math.floor(width / 56))
  const limit = count - Math.floor((count - 1 - selected) / capacity) * capacity
  const first = Math.max(0, limit - capacity)
  return { first, limit }
}
