export type SkillFeedbackRating = 'up' | 'down'

export type SkillFeedbackMine = {
  readonly rating: SkillFeedbackRating | string
  readonly comment?: string | null
  readonly updated_at: string
}

export type SkillFeedbackSummary = {
  readonly skill_id: string
  readonly up_count: number
  readonly down_count: number
  readonly mine?: SkillFeedbackMine | null
}

export type SkillFeedbackUpsert = {
  readonly rating: SkillFeedbackRating
  readonly comment?: string | null
}
