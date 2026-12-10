export type SkillUsageDailyPoint = {
  readonly date: string
  readonly tokens_in: number
  readonly tokens_out: number
  readonly cost_usd: number
  readonly execution_count: number
}

export type SkillUsageSummary = {
  readonly skill_id: string
  readonly days: number
  readonly tokens_in: number
  readonly tokens_out: number
  readonly cost_usd: number
  readonly priced_event_count: number
  readonly unpriced_token_event_count: number
  readonly evaluation_run_count: number
  readonly chat_execution_count: number
  readonly daily: readonly SkillUsageDailyPoint[]
}
